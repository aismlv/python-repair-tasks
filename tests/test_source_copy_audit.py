"""Enhanced scans are evidence only for their exact image and nonempty scope."""

import json
from types import SimpleNamespace

import pytest

from test_release_bundle import fresh_task as fresh_task
from workflow import dump, sha


@pytest.fixture
def audited_task(fresh_task):
    root, row, receipt, scan = fresh_task
    proof = json.loads((root / "provenance/task/final-isolation.json").read_text())
    modules = sorted(proof["observed"]["imports"])
    audit = root / "source-copy-audit.json"
    dump(
        audit,
        dict(
            source_index_sha256="a" * 64,
            passed=1,
            records=[
                dict(
                    task_id="task",
                    image_id=json.loads(scan.read_text())["image_id"],
                    modules=modules,
                    packages=sorted({name.split(".")[0] for name in modules}),
                    copies=[],
                    passed=True,
                )
            ],
        ),
    )
    descriptor = json.loads(receipt.read_text())
    descriptor["enhanced_source_copy_audit_sha256"] = sha(audit)
    dump(receipt, descriptor)
    row["qualification_sha256"] = sha(receipt)
    return root, row, receipt, audit


def refresh_descriptor(row, receipt, audit):
    descriptor = json.loads(receipt.read_text())
    descriptor["enhanced_source_copy_audit_sha256"] = sha(audit)
    dump(receipt, descriptor)
    row["qualification_sha256"] = sha(receipt)


def test_matching_enhanced_audit_is_accepted(audited_task):
    from hub_dataset import checked_task

    root, row, receipt, audit = audited_task
    assert checked_task(root, row)[3]["tested_platform"] == "linux/amd64"


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "tamper",
        "descriptor_downgrade",
        "empty_packages",
        "wrong_packages",
        "wrong_modules",
        "wrong_image",
        "copies",
        "error",
        "duplicate",
    ],
)
def test_export_check_rejects_audit_tamper_scope_and_link_downgrades(audited_task, change):
    from hub_dataset import checked_task

    root, row, receipt, audit = audited_task
    if change == "missing":
        audit.unlink()
    elif change == "tamper":
        audit.write_text(audit.read_text() + "\n")
    elif change == "descriptor_downgrade":
        descriptor = json.loads(receipt.read_text())
        descriptor.pop("enhanced_source_copy_audit_sha256")
        dump(receipt, descriptor)
        row["qualification_sha256"] = sha(receipt)
    else:
        data = json.loads(audit.read_text())
        record = data["records"][0]
        if change == "empty_packages":
            record["packages"] = []
        elif change == "wrong_packages":
            record["packages"] = ["other"]
        elif change == "wrong_modules":
            record["modules"] = ["other"]
        elif change == "wrong_image":
            record["image_id"] = "sha256:other"
        elif change == "copies":
            record["copies"] = ["/outside/library.py"]
        elif change == "error":
            record["error"] = "Scan did not finish"
        else:
            data["records"].append(dict(record))
        dump(audit, data)
        refresh_descriptor(row, receipt, audit)
    with pytest.raises(ValueError, match="Enhanced source-copy"):
        checked_task(root, row)


@pytest.mark.parametrize(
    "change",
    ["missing_member", "duplicate", "source_index", "passed_count", "copies", "empty_scope"],
)
def test_packager_rejects_incomplete_or_unscoped_audit_before_creating_output(tmp_path, change):
    from release_bundle import package

    run = tmp_path / "run"
    (run / "bundle").mkdir(parents=True)
    (run / "bundle/task-index.jsonl").write_text(json.dumps(dict(instance_id="task")) + "\n")
    index = tmp_path / "index.json"
    dump(index, dict(records=[dict(task_id="task", status="strict_pass")]))
    exclusions = tmp_path / "exclusions.json"
    dump(exclusions, dict(tasks={}))
    record = dict(task_id="task", passed=True, copies=[], modules=["library"], packages=["library"])
    data = dict(source_index_sha256=sha(index), passed=1, records=[record])
    if change == "missing_member":
        data["records"] = []
    elif change == "duplicate":
        data["records"].append(dict(record))
    elif change == "source_index":
        data["source_index_sha256"] = "changed"
    elif change == "passed_count":
        data["passed"] = 0
    elif change == "copies":
        record["copies"] = ["/outside/library.py"]
    else:
        record["packages"] = []
    audit = tmp_path / "audit.json"
    dump(audit, data)
    out = tmp_path / "packaged"
    with pytest.raises(ValueError, match="complete release selection"):
        package(run, index, exclusions, out, source_copy_audit=audit)
    assert not out.exists()


def export_audited_task(root, row, tmp_path, monkeypatch):
    import hub_dataset
    import recovery

    (root / "task-index.jsonl").write_text(json.dumps(row) + "\n")
    dump(root / "complete.json", dict(export_complete=True))
    dump(root / "provenance/environments.json", dict(images={}))
    dump(
        root / "qualification.json",
        dict(source_qualification_index_sha256="a" * 64, records=[dict(task_id="task")]),
    )
    dump(
        root / "quality-review.json",
        dict(
            records=[
                dict(task_id="task", verdict="aligned", reason="Synthetic checked evidence fixture")
            ]
        ),
    )
    monkeypatch.setattr(recovery, "Bundle", lambda root: SimpleNamespace(environments={}))
    policy = dict(tasks={}, require_strict_isolation=True)
    release = tmp_path / "release"
    hub_dataset.export(
        root,
        release,
        licenses={"task": dict(components=dict(repository_terms="Fixture terms"))},
        exclusions=policy,
    )
    return release


def test_preflight_preserves_exact_source_index_binding(audited_task, tmp_path, monkeypatch):
    import release_preflight

    root, row, receipt, audit = audited_task
    release = export_audited_task(root, row, tmp_path, monkeypatch)
    monkeypatch.setattr(release_preflight, "Bundle", lambda root: SimpleNamespace(environments={}))
    result = release_preflight.inspect_release(release, tmp_path / "preflight.json")
    assert result["verified"] and result["tasks"] == 1


def test_preflight_rejects_audit_from_different_qualification_index(
    audited_task, tmp_path, monkeypatch
):
    import release_preflight

    root, row, receipt, audit = audited_task
    data = json.loads(audit.read_text())
    data["source_index_sha256"] = "b" * 64
    dump(audit, data)
    refresh_descriptor(row, receipt, audit)
    release = export_audited_task(root, row, tmp_path, monkeypatch)
    monkeypatch.setattr(release_preflight, "Bundle", lambda root: SimpleNamespace(environments={}))
    with pytest.raises(ValueError, match="audit coverage differs"):
        release_preflight.inspect_release(release, tmp_path / "preflight.json")
