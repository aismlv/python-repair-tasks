"""Scan real fixture paths through mocked Docker; never execute library files."""

import json
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import image_leak
from workflow import dump, sha


@pytest.fixture
def scanner_filesystem(tmp_path, monkeypatch):
    root = tmp_path / "image"
    workspace = root / "workspace"
    workspace.mkdir(parents=True)
    real_run = subprocess.run

    def docker(argv, **kwargs):
        assert argv[:2] == ["docker", "run"]
        offset = argv.index("-c")
        script = argv[offset + 1]
        # Only the scanner itself runs, confined to this temporary fixture tree.
        script = script.replace("cd /workspace", "cd " + shlex.quote(str(workspace)))
        script = script.replace("-path /workspace", "-path " + shlex.quote(str(workspace)))
        script = script.replace("find / ", "find " + shlex.quote(str(root)) + " ")
        return real_run(
            ["sh", "-c", script, *argv[offset + 2 :]], capture_output=True, text=True, timeout=10
        )

    monkeypatch.setattr(image_leak.subprocess, "run", docker)

    def write(name):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Fixture bytes, never imported\n")
        return str(path)

    return root, write


@pytest.mark.parametrize("extension", ["py", "pyi"])
def test_single_file_module_discovery_finds_sources_stubs_bytecode_and_archives(
    scanner_filesystem, extension
):
    root, write = scanner_filesystem
    write("workspace/src/typing_extensions." + extension)
    names = [
        "usr/local/lib/python3.12/site-packages/pip/_vendor/typing_extensions.py",
        "opt/task-venv/lib/python3.12/site-packages/vendor/typing_extensions.pyi",
        "root/.cache/typing_extensions.pyc",
        "root/.cache/__pycache__/typing_extensions.cpython-312.opt-1.pyc",
        "root/.cache/typing_extensions-4.0-py3-none-any.whl",
        "root/.cache/typing_extensions-4.0.tar.gz",
    ]
    expected = {write(name) for name in names}
    write("root/.cache/typing_extensions-4.0.editable-py3-none-any.whl")
    packages, copies = image_leak.scan("fixture")
    assert packages == ["typing_extensions"] and set(copies) == expected
    assert not any(str(root / "workspace") in path for path in copies)


@pytest.mark.parametrize(
    "marker",
    ["__init__.py", "__init__.pyi", "__init__.pyc", "__pycache__/__init__.cpython-312.pyc"],
)
def test_explicit_dotted_scope_includes_package_copies_of_each_kind(scanner_filesystem, marker):
    _, write = scanner_filesystem
    write("workspace/src/library/__init__.py")
    expected = write("usr/local/lib/python3.12/site-packages/pip/_vendor/library/" + marker)
    packages, copies = image_leak.scan("fixture", modules=["library.submodule", "library"])
    assert packages == ["library"] and copies == [
        str(
            Path(expected).parents[1]
            if marker.startswith("__pycache__/")
            else Path(expected).parent
        )
    ]


def test_explicit_module_is_not_lost_to_dev_directory_skip_list(scanner_filesystem):
    _, write = scanner_filesystem
    write("workspace/utils.py")
    copy = write("root/.cache/utils.py")
    assert image_leak.scan("fixture", modules=["utils"]) == (["utils"], [copy])


def test_empty_discovered_scope_fails_closed(scanner_filesystem):
    with pytest.raises(RuntimeError, match="No library modules"):
        image_leak.scan("fixture")


@pytest.mark.parametrize(
    "modules", [[], "typing_extensions", ["bad;command"], ["../library"], ["a..b"], [None]]
)
def test_invalid_explicit_scope_is_rejected_before_docker(monkeypatch, modules):
    monkeypatch.setattr(
        image_leak.subprocess,
        "run",
        lambda *a, **kw: pytest.fail("Invalid module must not launch Docker"),
    )
    with pytest.raises(ValueError, match="module identifiers"):
        image_leak.scan("fixture", modules=modules)


def test_successful_process_without_reported_scope_is_not_clean(monkeypatch):
    monkeypatch.setattr(
        image_leak.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout="PKGS\n", stderr=""),
    )
    with pytest.raises(RuntimeError, match="No library modules"):
        image_leak.scan("fixture")


def test_clean_uses_actual_amd64_platform_and_rescans_recorded_scope(tmp_path, monkeypatch):
    found = tmp_path / "scan.jsonl"
    found.write_text(
        json.dumps(
            dict(
                task_id="task",
                packages=["typing_extensions"],
                copies=["/usr/local/lib/python3.12/site-packages/pip/_vendor/typing_extensions.py"],
            )
        )
        + "\n"
    )
    mapping = tmp_path / "images.json"
    dump(
        mapping,
        dict(
            tasks={
                "task": dict(
                    status="built", rebuilt_tag="local/base", rebuilt_image_id="sha256:old"
                )
            }
        ),
    )
    commands = []
    scopes = []

    def docker(argv, **kwargs):
        commands.append(argv)
        if argv[:3] == ["docker", "image", "inspect"]:
            stdout = (
                "sha256:clean\n"
                if "--format" in argv
                else json.dumps([dict(Id="sha256:old", Os="linux", Architecture="amd64")])
            )
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        assert argv[:2] == ["docker", "build"]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(image_leak.subprocess, "run", docker)
    monkeypatch.setattr(
        image_leak,
        "scan",
        lambda image, modules=None: scopes.append((image, modules)) or (modules, []),
    )
    args = SimpleNamespace(scan=found, image_map=mapping, out=tmp_path / "cleaned", workers=1)
    image_leak.clean_cmd(args)
    build = next(argv for argv in commands if argv[:2] == ["docker", "build"])
    assert build[build.index("--platform") + 1] == "linux/amd64"
    assert scopes == [("sha256:clean", ["typing_extensions"])]
    result = json.loads((args.out / "image-map.json").read_text())["tasks"]["task"]
    assert result["status"] == "built" and result["source_copy_packages"] == ["typing_extensions"]


def test_clean_refuses_legacy_empty_scan_scope(tmp_path, monkeypatch):
    found = tmp_path / "scan.jsonl"
    found.write_text(
        json.dumps(dict(task_id="task", packages=[], copies=["/root/.cache/library.py"])) + "\n"
    )
    mapping = tmp_path / "images.json"
    dump(mapping, dict(tasks={"task": dict(status="built")}))
    monkeypatch.setattr(
        image_leak.subprocess, "run", lambda *a, **kw: pytest.fail("Empty scope must not build")
    )
    args = SimpleNamespace(scan=found, image_map=mapping, out=tmp_path / "cleaned", workers=1)
    image_leak.clean_cmd(args)
    assert (
        json.loads((args.out / "image-map.json").read_text())["tasks"]["task"]["status"]
        == "clean_failed"
    )


def test_qualification_cleanup_preserves_explicit_module_scope(tmp_path, monkeypatch):
    import qualify

    scopes = []

    def scan(image, modules=None):
        scopes.append(modules)
        return ["library"], ["/root/.cache/library.py"] if len(scopes) == 1 else []

    monkeypatch.setattr(image_leak, "scan", scan)
    monkeypatch.setattr(
        qualify.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        qualify, "command", lambda *a, **kw: SimpleNamespace(stdout="sha256:clean\n")
    )
    image, tag = qualify.hygienic(
        "sha256:old", "local/base", "linux/amd64", tmp_path, modules=["library.submodule"]
    )
    assert scopes == [["library.submodule"], ["library"]]
    assert image == "sha256:clean" and tag == "local/base-clean"
    assert json.loads((tmp_path / "source-copy-scan.json").read_text())["packages"] == ["library"]


@pytest.mark.parametrize("bound", [True, False])
def test_qualification_gets_module_scope_from_bound_proof_before_cleaning(
    tmp_path, monkeypatch, bound
):
    import qualify

    bundle = tmp_path / "bundle"
    task = bundle / "evaluator-tasks/task"
    (task / "environment").mkdir(parents=True)
    (task / "environment/Dockerfile").write_text("FROM local/original\n")
    proof = bundle / "provenance/task/final-isolation.json"
    dump(
        proof,
        dict(observed=dict(imports={"typing_extensions": "/workspace/src/typing_extensions.py"})),
    )
    row = dict(
        instance_id="task",
        repo="owner/repo",
        controls_sha256="c" * 64,
        task_dir="evaluator-tasks/task",
    )
    monkeypatch.setattr(
        qualify,
        "checked_task",
        lambda *a: (
            None,
            None,
            None,
            dict(isolation_receipt_sha256=sha(proof) if bound else "changed"),
        ),
    )
    calls = []

    def build(*args):
        calls.append("build")
        folder = tmp_path / "build/tasks/task/environment"
        folder.mkdir(parents=True)
        (folder / "Dockerfile").write_text("FROM local/rebuilt\n")
        return dict(
            status="built",
            dirty_workspace=False,
            rebuilt_image_id="sha256:image",
            rebuilt_tag="local/task",
        )

    rebuilder = SimpleNamespace(bundle_root=bundle, out=tmp_path / "build", build_task=build)

    def hygienic(*args, modules=None):
        calls.append(modules)
        raise RuntimeError("Stop after observing bound scope")

    monkeypatch.setattr(qualify, "hygienic", hygienic)
    result = qualify.task(rebuilder, row, {}, "linux/amd64", dict(selection_sha256="s" * 64))
    if bound:
        assert calls == ["build", ["typing_extensions"]]
    else:
        assert calls == [] and "proof changed" in result["error"]


@pytest.mark.parametrize("parent_drift", [False, True])
def test_recovery_checks_entire_chain_before_scan_and_controls(tmp_path, monkeypatch, parent_drift):
    import hub_dataset
    import isolation
    import recovery

    monkeypatch.setattr(hub_dataset, "checked_task", lambda *a: None)
    bundle = tmp_path / "bundle"
    source = bundle / "evaluator-tasks/task"
    (source / "environment").mkdir(parents=True)
    (source / "environment/Dockerfile").write_text("FROM local/base\n")
    control_path = bundle / "provenance/task/controls/controls.json"
    dump(
        control_path,
        dict(task_hashes={"environment/Dockerfile": sha(source / "environment/Dockerfile")}),
    )
    row = dict(instance_id="task", repo="owner/repo", base_commit="a" * 40, image_id="sha256:old")
    (bundle / "task-index.jsonl").write_text(json.dumps(row) + "\n")
    installed = tmp_path / "installed.txt"
    installed.write_text("pytest==9.0.2\n")
    recipe = dict(
        original="/original/image.json",
        parents={},
        metadata=dict(
            repo="owner/repo",
            ref="a" * 40,
            platform="linux/amd64",
            image_digest="sha256:" + "b" * 64,
        ),
    )

    def context(recipe, destination):
        destination.mkdir()
        (destination / "Dockerfile").write_text("FROM python:3.12\n")
        return destination

    parent = dict(
        recipe,
        original="/parent/image.json",
        metadata=dict(recipe["metadata"], image_digest="sha256:" + "a" * 64),
    )
    files = {"/original/installed.txt": installed, "/parent/installed.txt": installed}
    portable = SimpleNamespace(
        root=bundle,
        files=files,
        plan=lambda tag: [parent, recipe],
        recipe=lambda tag: recipe,
        context=context,
    )
    monkeypatch.setattr(recovery, "Bundle", lambda path: portable)
    monkeypatch.setattr(
        isolation, "validate_receipt", lambda *a, **kw: dict(modules=["typing_extensions"])
    )

    def command(argv, *args, **kwargs):
        if argv[:2] == ["docker", "run"]:
            drifted = parent_drift and any(str(value).endswith("-" + "a" * 12) for value in argv)
            return SimpleNamespace(
                stdout="pytest==9.0.1\n" if drifted else "pytest==9.0.2\n", returncode=0
            )
        return SimpleNamespace(stdout="sha256:new\n", returncode=0)

    monkeypatch.setattr(recovery, "command", command)
    monkeypatch.setattr(
        recovery,
        "controls",
        lambda args: dump(args.out / "controls.json", dict(qualified=True, image_id="sha256:new")),
    )
    monkeypatch.setattr(isolation, "audit", lambda *a, **kw: dict(passed=True))
    scopes = []
    monkeypatch.setattr(
        image_leak, "scan", lambda image, modules=None: scopes.append(modules) or (modules, [])
    )
    output = tmp_path / "recovered"
    if parent_drift:
        with pytest.raises(RuntimeError, match="bootstrap dependency versions"):
            recovery.recover(bundle, "task", output)
        failure = json.loads((output / "failure.json").read_text())
        assert [row["installed_versions_match"] for row in failure["version_checks"]] == [
            False,
            True,
        ]
        assert failure["all_bootstrap_versions_match"] is False
        assert not scopes and not (output / "controls").exists()
    else:
        result = recovery.recover(bundle, "task", output)
        assert result["qualified"] and result["all_bootstrap_versions_match"] is True
        assert scopes == [["typing_extensions"]]


def test_package_target_ignores_hypothesis_adapter_but_keeps_real_package_copies(
    scanner_filesystem,
):
    _, write = scanner_filesystem
    write("workspace/lark/__init__.py")
    write("usr/local/lib/python3.12/site-packages/hypothesis/extra/lark.py")
    write("root/.cache/uv/archive/hypothesis/extra/lark.py")
    vendored = write("usr/local/lib/python3.12/site-packages/vendor/lark/__init__.py")
    wheel = write("root/.cache/lark-1.0-py3-none-any.whl")
    packages, copies = image_leak.scan("fixture", modules=["lark"])
    assert packages == ["lark"] and set(copies) == {str(Path(vendored).parent), wheel}


def test_mixed_package_and_module_scope_uses_each_checkout_source_kind(scanner_filesystem):
    _, write = scanner_filesystem
    write("workspace/src/lark/__init__.py")
    write("workspace/src/typing_extensions.py")
    write("usr/local/lib/python3.12/site-packages/hypothesis/extra/lark.py")
    vendored = write("usr/local/lib/python3.12/site-packages/pip/_vendor/typing_extensions.py")
    assert image_leak.scan("fixture", modules=["lark", "typing_extensions"]) == (
        ["lark", "typing_extensions"],
        [vendored],
    )


def test_explicit_scope_with_unknown_source_kind_fails_closed(scanner_filesystem):
    with pytest.raises(RuntimeError, match="Cannot determine checkout source kind"):
        image_leak.scan("fixture", modules=["unknown_library"])


def test_known_typeshed_stub_only_packages_are_metadata_not_runtime_copies(scanner_filesystem):
    _, write = scanner_filesystem
    write("workspace/tqdm/__init__.py")
    for root in [
        "opt/task-venv/lib/python3.12/site-packages/jedi/third_party/typeshed/stubs/tqdm/tqdm",
        "root/.cache/uv/archive/jedi/third_party/typeshed/stubs/tqdm/tqdm",
    ]:
        write(root + "/__init__.pyi")
        write(root + "/std.pyi")
        write(root + "/contrib/helpers.pyi")
    implementation = write("usr/local/lib/python3.12/site-packages/vendor/tqdm/__init__.py")
    assert image_leak.scan("fixture", modules=["tqdm"]) == (
        ["tqdm"],
        [str(Path(implementation).parent)],
    )


@pytest.mark.parametrize("runtime_file", ["std.py", "__pycache__/std.cpython-312.pyc", "native.so"])
def test_typeshed_path_does_not_hide_runtime_source_bytecode_or_binary(
    scanner_filesystem, runtime_file
):
    _, write = scanner_filesystem
    write("workspace/tqdm/__init__.py")
    root = "opt/task-venv/lib/python3.12/site-packages/jedi/third_party/typeshed/stubs/tqdm/tqdm"
    marker = write(root + "/__init__.pyi")
    write(root + "/" + runtime_file)
    assert image_leak.scan("fixture", modules=["tqdm"]) == (["tqdm"], [str(Path(marker).parent)])


def test_typeshed_stub_symlink_is_not_silently_treated_as_metadata(scanner_filesystem):
    _, write = scanner_filesystem
    write("workspace/tqdm/__init__.py")
    root = "opt/task-venv/lib/python3.12/site-packages/jedi/third_party/typeshed/stubs/tqdm/tqdm"
    marker = write(root + "/__init__.pyi")
    target = write("elsewhere/implementation.py")
    (Path(marker).parent / "std.pyi").symlink_to(target)
    assert image_leak.scan("fixture", modules=["tqdm"]) == (["tqdm"], [str(Path(marker).parent)])
