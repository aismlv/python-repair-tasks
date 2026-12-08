"""Portable releases retain tested inputs and fail closed on missing evidence."""

import json
from types import SimpleNamespace

import pytest

from release_bundle import bound_file, verify_recipe
from workflow import dump, sha


@pytest.mark.parametrize(
    "name", ["attempts/0001/source-copy-scan.json", "attempts/0001/controls/run.json"]
)
def test_bound_qualification_evidence_rejects_changed_bytes(tmp_path, name):
    artifact = tmp_path / name
    dump(artifact, dict(passed=True, setting=600))
    result = tmp_path / "result.json"
    dump(result, dict(qualified=True, evidence={name: sha(artifact)}))
    bound_file(artifact, result)
    dump(artifact, dict(passed=True, setting=1800))
    with pytest.raises(ValueError, match="changed qualification evidence"):
        bound_file(artifact, result)


def test_success_flag_does_not_replace_missing_evidence_binding(tmp_path):
    artifact = tmp_path / "source-copy-scan.json"
    dump(artifact, dict(passed=True))
    result = tmp_path / "result.json"
    dump(result, dict(qualified=True, evidence={}))
    with pytest.raises(ValueError, match="Unbound"):
        bound_file(artifact, result)


@pytest.fixture
def rebuilt_recipe(tmp_path):
    original = "/portable/original/child"
    source = tmp_path / "frozen"
    source.mkdir()
    contents = {
        "context/Dockerfile": "FROM local/old-parent\nCOPY dependencies.lock /opt/dependencies.lock\nCOPY helper.py /opt/helper.py\n",
        "context/dependencies.lock": "pytest==9.0.2\n",
        "context/helper.py": "VALUE = 1\n",
        "installed.txt": "pytest==9.0.2\n",
    }
    files = {}
    for name, text in contents.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        files[original + "/" + name] = path
    unrelated = tmp_path / "unrelated"
    unrelated.write_text("must not enter this build context")
    files["/portable/original/another/context/unrelated.py"] = unrelated
    bundle = SimpleNamespace(files=files)
    recipe = dict(
        original=original + "/image.json",
        dockerfile=original + "/context/Dockerfile",
        parents={"local/old-parent": "sha256:" + "a" * 64},
    )
    records = {"sha256:" + "a" * 64: dict(tag="local/tested-parent")}
    folder = tmp_path / "rebuilt"
    (folder / "context").mkdir(parents=True)
    for name, text in contents.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text.replace("FROM local/old-parent\n", "FROM local/tested-parent\n"))
    return bundle, recipe, folder, records


def test_recipe_accepts_only_recorded_parent_substitution(rebuilt_recipe):
    bundle, recipe, folder, records = rebuilt_recipe
    before = {key: sha(path) for key, path in bundle.files.items()}
    verify_recipe(bundle, recipe, folder, records)
    assert {key: sha(path) for key, path in bundle.files.items()} == before


@pytest.mark.parametrize(
    "change", ["unrecorded_parent", "extra_command", "lock", "helper", "missing", "extra"]
)
def test_recipe_rejects_other_context_changes(rebuilt_recipe, change):
    bundle, recipe, folder, records = rebuilt_recipe
    context = folder / "context"
    if change == "unrecorded_parent":
        p = context / "Dockerfile"
        p.write_text(p.read_text().replace("local/tested-parent", "local/untested-parent"))
    elif change == "extra_command":
        with (context / "Dockerfile").open("a") as stream:
            stream.write("RUN echo different\n")
    elif change == "lock":
        (context / "dependencies.lock").write_text("pytest==8.0.0\n")
    elif change == "helper":
        (context / "helper.py").write_text("VALUE = 2\n")
    elif change == "missing":
        (context / "helper.py").unlink()
    else:
        (context / "unexpected.py").write_text("UNTESTED = True\n")
    with pytest.raises(ValueError, match="recipe inputs differ"):
        verify_recipe(bundle, recipe, folder, records)


def test_recipe_rejects_dependency_inventory_drift(rebuilt_recipe):
    bundle, recipe, folder, records = rebuilt_recipe
    (folder / "installed.txt").write_text("pytest==8.0.0\n")
    with pytest.raises(ValueError, match="dependency inventory differs"):
        verify_recipe(bundle, recipe, folder, records)


def test_packaged_parent_metadata_shape_is_traversable_by_inventory(tmp_path):
    from inventory import inventory
    from recovery import parent_links

    for name, digest, parent in [("parent", "a" * 64, None), ("child", "b" * 64, "parent")]:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "context").mkdir()
        (folder / "context/Dockerfile").write_text(
            "FROM local/parent\n" if parent else "FROM python:3.12-slim\n"
        )
        metadata = dict(image_tag="local/" + name, image_digest="sha256:" + digest)
        if parent:
            metadata["parents"] = [dict(source_metadata=str(tmp_path / parent / "image.json"))]
        dump(folder / "image.json", metadata)
    child = tmp_path / "child/image.json"
    metadata = json.loads(child.read_text())
    assert list(parent_links(metadata)) == [str(tmp_path / "parent/image.json")]
    output = tmp_path / "inventory.json"
    inventory([child], output)
    assert set(json.loads(output.read_text())["images"]) == {"local/parent", "local/child"}


@pytest.fixture
def fresh_task(tmp_path):
    from test_hub_dataset import fixture

    row = fixture(tmp_path)
    provenance = tmp_path / "provenance/task"
    old_controls = tmp_path / row["controls"]
    control = json.loads(old_controls.read_text())
    control["target_platform"] = "linux/amd64"
    controls = provenance / "controls/controls.json"
    dump(controls, control)
    row.update(controls=str(controls.relative_to(tmp_path)), controls_sha256=sha(controls))
    proof = provenance / "final-isolation.json"
    data = json.loads(proof.read_text())
    data["controls_sha256"] = sha(controls)
    dump(proof, data)
    scan = provenance / "source-copy-scan.json"
    dump(scan, dict(image_id=control["image_id"], passed=True, copies=[], tag="local/tested-task"))
    receipt = provenance / "qualification.json"
    dump(
        receipt,
        dict(
            platform="linux/amd64",
            image_id=control["image_id"],
            controls_sha256=sha(controls),
            source_isolation_sha256=sha(proof),
            source_copy_scan_sha256=sha(scan),
            bootstrap_versions_match=True,
            source_copy_hygiene=True,
            test_timeout_seconds=1800,
            isolation_timeout_seconds=300,
        ),
    )
    row.update(qualification=str(receipt.relative_to(tmp_path)), qualification_sha256=sha(receipt))
    return tmp_path, row, receipt, scan


def test_fresh_record_retains_current_qualification(fresh_task):
    from hub_dataset import checked_task

    root, row, receipt, scan = fresh_task
    record = checked_task(root, row)[3]
    assert record["tested_platform"] == "linux/amd64"
    assert record["tested_image_id"] == json.loads(scan.read_text())["image_id"]
    assert record["qualification_receipt_sha256"] == sha(receipt)
    assert record["qualification"].startswith("Fresh Linux AMD64")


@pytest.mark.parametrize("changed", ["descriptor", "scan"])
def test_fresh_record_rejects_tampered_qualification_bytes(fresh_task, changed):
    from hub_dataset import checked_task

    root, row, receipt, scan = fresh_task
    path = receipt if changed == "descriptor" else scan
    data = json.loads(path.read_text())
    data["changed_after_qualification"] = True
    dump(path, data)
    with pytest.raises(ValueError, match="qualification.*(differs|hash)"):
        checked_task(root, row)


def test_fresh_record_cannot_downgrade_when_indexed_receipt_is_missing(fresh_task):
    from hub_dataset import checked_task

    root, row, receipt, _ = fresh_task
    receipt.unlink()
    with pytest.raises(ValueError, match="[Qq]ualification"):
        checked_task(root, row)


def test_recovery_rejects_missing_indexed_receipt_before_any_command(
    fresh_task, tmp_path, monkeypatch
):
    import recovery

    root, row, receipt, _ = fresh_task
    receipt.unlink()
    (root / "task-index.jsonl").write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(recovery, "Bundle", lambda path: SimpleNamespace(root=root))
    monkeypatch.setattr(
        recovery,
        "command",
        lambda *a, **kw: pytest.fail("Missing qualification must fail before commands"),
    )
    with pytest.raises(ValueError, match="[Qq]ualification"):
        recovery.recover(root, "task", tmp_path / "recovered")
