import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import qualify
from rebuild_images import Rebuilder
from test_repair_recovery import bundle_fixture
from workflow import sha


def test_completed_evidence_cannot_be_reused_after_tampering(tmp_path):
    artifact = tmp_path / "test-output"
    artifact.write_text("original")
    path = tmp_path / "result.json"
    identity = dict(task_id="task", platform="linux/arm64")
    path.write_text(json.dumps(dict(identity=identity, evidence={"test-output": sha(artifact)})))
    assert qualify.valid_result(path, identity)
    artifact.write_text("changed")
    with pytest.raises(ValueError, match="evidence changed"):
        qualify.valid_result(path, identity)


def test_completed_identity_cannot_move_architectures(tmp_path):
    p = tmp_path / "result.json"
    p.write_text(json.dumps(dict(identity={"platform": "linux/arm64"}, evidence={})))
    with pytest.raises(ValueError, match="identity changed"):
        qualify.valid_result(p, {"platform": "linux/amd64"})


def test_architecture_override_does_not_modify_frozen_recipe(tmp_path, monkeypatch):
    bundle = bundle_fixture(tmp_path)
    # The fixture's label names are opaque portable paths; no task execution.
    (bundle / "task-index.jsonl").write_text("")
    obj = Rebuilder(bundle, tmp_path / "build", target_platform="linux/amd64")
    recipe = obj.bundle.plan("local/base:root")[0]
    before = obj.bundle.files[recipe["dockerfile"]].read_bytes()
    calls = []

    def run(args, log, **kw):
        calls.append(list(map(str, args)))
        Path(log).write_text("mock")
        if args[1:3] == ["image", "inspect"]:
            return ("sha256:" + "f" * 64 + "\nSTDERR:\n", 0)
        if args[1] == "run":
            return ("pytest==9.0.2\nSTDERR:\n", 0)
        return ("\nSTDERR:\n", 0)

    monkeypatch.setattr("rebuild_images.run", run)
    result = obj.build_recipe(recipe, {}, {})
    assert result["platform"] == "linux/amd64" and result["original_platform"] == "linux/arm64"
    build = next(c for c in calls if c[:2] == ["docker", "build"])
    assert build[build.index("--platform") + 1] == "linux/amd64" and "--no-cache" in build
    assert obj.bundle.files[recipe["dockerfile"]].read_bytes() == before


def test_interrupted_build_directory_is_preserved(tmp_path, monkeypatch):
    bundle = bundle_fixture(tmp_path)
    (bundle / "task-index.jsonl").write_text("")
    obj = Rebuilder(bundle, tmp_path / "build", target_platform="linux/arm64")
    recipe = obj.bundle.plan("local/base:root")[0]
    folder = obj.env_dir / ("a" * 12)
    folder.mkdir(parents=True)
    (folder / "old.log").write_text("interrupted evidence")
    monkeypatch.setattr(
        "rebuild_images.run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("build failed"))
    )
    with pytest.raises(RuntimeError):
        obj.build_recipe(recipe, {}, {})
    saved = list(obj.env_dir.glob("a*-interrupted-*/old.log"))
    assert len(saved) == 1 and saved[0].read_text() == "interrupted evidence"


def test_launchd_path_includes_configured_docker_credential_helper(monkeypatch):
    import launch_qualification

    locations = {
        "docker": "/opt/homebrew/bin/docker",
        "git": "/usr/bin/git",
        "docker-credential-desktop": "/example/docker/bin/docker-credential-desktop",
    }
    monkeypatch.setattr(launch_qualification.shutil, "which", locations.get)
    assert "/example/docker/bin" in launch_qualification.launcher_path().split(":")


@pytest.fixture
def small_release_prepare(tmp_path, monkeypatch):
    """Exercise preparation with synthetic metadata and no task execution."""
    import io
    import tarfile

    release = tmp_path / "release"
    release.mkdir()
    monkeypatch.setattr(qualify, "verify", lambda folder: dict(verified=True))
    monkeypatch.setattr(qualify, "checked_task", lambda bundle, row: None)

    class Planner:
        def __init__(self, *args):
            self.bundle = SimpleNamespace(plan=lambda tag: range(depths[tag]))

        def task_tag(self, row):
            return row["instance_id"]

    monkeypatch.setattr(qualify, "Rebuilder", Planner)
    depths = {}

    def prepare(rows):
        depths.update({row["instance_id"]: row.pop("depth", 1) for row in rows})
        data = "".join(json.dumps(row) + "\n" for row in rows).encode()
        with tarfile.open(release / "task-assets.tar.gz", "w:gz") as archive:
            entry = tarfile.TarInfo("task-index.jsonl")
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
        (release / "checksums.json").write_text("{}")
        out = tmp_path / "qualification"
        result = qualify.prepare(release, out, ["linux/amd64"], 1)
        return result, json.loads((out / "selection.json").read_text())

    return prepare


def test_prepare_supports_single_repository_release(small_release_prepare):
    result, selection = small_release_prepare(
        [
            dict(instance_id="click-shallow", repo="pallets/click", depth=1),
            dict(instance_id="click-deep", repo="pallets/click", depth=2),
        ]
    )
    assert result["tasks"] == 2 and result["pilot"] == ["click-deep"]
    assert {row["instance_id"] for row in selection["tasks"]} == {"click-shallow", "click-deep"}
    assert selection["platforms"] == ["linux/amd64"] and selection["tooling_hashes"]


def test_prepare_preserves_original_preferred_pilot(small_release_prepare):
    preferred = [
        "lepture/mistune",
        "pypa/packaging",
        "pylint-dev/astroid",
        "sympy/sympy",
        "pytest-dev/pytest",
    ]
    rows = [dict(instance_id=repo.replace("/", "__"), repo=repo) for repo in reversed(preferred)]
    rows.append(dict(instance_id="click", repo="pallets/click", depth=9))
    result, _ = small_release_prepare(rows)
    assert result["pilot"] == [repo.replace("/", "__") for repo in preferred]


def test_rebuild_cli_uses_current_recovery_hash_without_bundled_tooling(tmp_path, monkeypatch):
    import rebuild_images

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    out = tmp_path / "build"

    class Builder:
        def __init__(self, *args):
            self.bundle_root = bundle
            self.out = out
            self.rows = {"task": dict(instance_id="task", repo="owner/repo", base_commit="a" * 40)}

        def task_tag(self, row):
            return "local/bootstrap"

        def build_environment(self, *args):
            return dict(status="built")

        def build_task(self, *args):
            return dict(instance_id="task", status="built")

    monkeypatch.setattr(rebuild_images, "Rebuilder", Builder)
    monkeypatch.setattr(
        sys,
        "argv",
        ["rebuild_images.py", "--bundle", str(bundle), "--out", str(out)],
    )
    rebuild_images.main()
    record = json.loads((out / "run.json").read_text())
    assert record["recovery_sha256"] == sha(Path(rebuild_images.__file__).with_name("recovery.py"))
    assert json.loads((out / "image-map.json").read_text())["counts"] == dict(built=1, failed=0)
    assert not (bundle / "provenance/tooling/recovery.py").exists()


@pytest.mark.parametrize("platform,test_timeout", [("linux/arm64", 180), ("linux/amd64", 600)])
def test_legacy_bundle_keeps_architecture_timeouts(tmp_path, platform, test_timeout):
    assert qualify.task_timeouts(tmp_path, "task", platform) == dict(
        test_timeout_seconds=test_timeout, isolation_timeout_seconds=60
    )


def test_packaged_qualification_supplies_task_specific_limits(tmp_path):
    path = tmp_path / "provenance/task/qualification.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            dict(platform="linux/amd64", test_timeout_seconds=1800, isolation_timeout_seconds=300)
        )
    )
    assert qualify.task_timeouts(tmp_path, "task", "linux/amd64") == dict(
        test_timeout_seconds=1800, isolation_timeout_seconds=300
    )
    assert qualify.task_timeouts(tmp_path, "task", "linux/arm64") == dict(
        test_timeout_seconds=180, isolation_timeout_seconds=60
    )


@pytest.mark.parametrize("value", [0, -1, True, 1.5, float("inf"), float("nan"), "600", None])
@pytest.mark.parametrize("field", ["test_timeout_seconds", "isolation_timeout_seconds"])
def test_packaged_qualification_rejects_invalid_limits(tmp_path, value, field):
    path = tmp_path / "provenance/task/qualification.json"
    path.parent.mkdir(parents=True)
    record = dict(platform="linux/amd64", test_timeout_seconds=600, isolation_timeout_seconds=300)
    record[field] = value
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="positive integer"):
        qualify.task_timeouts(tmp_path, "task", "linux/amd64")


def test_invalid_task_limits_stop_before_build_and_changed_receipt_cannot_resume(
    tmp_path, monkeypatch
):
    bundle = tmp_path / "bundle"
    receipt = bundle / "provenance/task/qualification.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(
        json.dumps(
            dict(platform="linux/amd64", test_timeout_seconds=0, isolation_timeout_seconds=300)
        )
    )
    rebuilder = SimpleNamespace(
        bundle_root=bundle,
        out=tmp_path / "build",
        build_task=lambda *a: pytest.fail("Invalid qualification limits must stop before building"),
    )
    row = dict(instance_id="task", repo="owner/repo", controls_sha256="f" * 64)
    monkeypatch.setattr(qualify, "checked_task", lambda *args: (None, None, None, {}))
    result = qualify.task(rebuilder, row, {}, "linux/amd64", dict(selection_sha256="a" * 64))
    assert not result["qualified"] and result["error_type"] == "ValueError"
    assert result["identity"]["qualification_sha256"] == sha(receipt)
    receipt.write_text(
        json.dumps(
            dict(platform="linux/amd64", test_timeout_seconds=1800, isolation_timeout_seconds=300)
        )
    )
    with pytest.raises(ValueError, match="identity changed"):
        qualify.task(rebuilder, row, {}, "linux/amd64", dict(selection_sha256="a" * 64))
