"""Observed isolation limits retain proof identity and differ from recovery advice."""

import json

import pytest

from release_bundle import isolation_settings_map
from test_release_bundle import fresh_task as fresh_task
from workflow import dump, sha


def settings_document(task="task", proof="p" * 64):
    return dict(
        source_qualification_index_sha256="index",
        sources={"original": dict(method="Bound frozen runner source")},
        records=[
            dict(
                task_id=task,
                source_isolation_sha256=proof,
                isolation_timeout_seconds=60,
                recovery_isolation_timeout_seconds=300,
                settings_source="original",
            )
        ],
    )


@pytest.mark.parametrize(
    "change", [None, "proof", "coverage", "index", "boolean", "missing_source"]
)
def test_packaging_observed_settings_must_match_bound_proofs(tmp_path, change):
    index = tmp_path / "index.json"
    dump(index, dict(records=[]))
    data = settings_document()
    data["source_qualification_index_sha256"] = sha(index)
    if change == "proof":
        data["records"][0]["source_isolation_sha256"] = "wrong"
    elif change == "coverage":
        data["records"].append(data["records"][0])
    elif change == "index":
        data["source_qualification_index_sha256"] = "wrong"
    elif change == "boolean":
        data["records"][0]["isolation_timeout_seconds"] = True
    elif change == "missing_source":
        data["sources"] = {}
    path = tmp_path / "settings.json"
    dump(path, data)
    chosen = {"task": dict(source_isolation=dict(sha256="p" * 64))}
    if change:
        with pytest.raises(ValueError, match="Isolation settings"):
            isolation_settings_map(path, index, chosen)
    else:
        observed = isolation_settings_map(path, index, chosen)["task"]
        assert (
            observed["isolation_timeout_seconds"] == 60
            and observed["recovery_isolation_timeout_seconds"] == 300
        )


@pytest.mark.parametrize("change", [None, "limit", "proof", "missing", "downgrade"])
def test_export_preserves_observed_and_recovery_timeout_binding(fresh_task, change):
    from hub_dataset import checked_task

    root, row, receipt, _ = fresh_task
    settings = root / "qualification-settings.json"
    data = settings_document(proof=sha(root / "provenance/task/final-isolation.json"))
    if change == "proof":
        data["records"][0]["source_isolation_sha256"] = "wrong"
    dump(settings, data)
    descriptor = json.loads(receipt.read_text())
    descriptor.update(
        isolation_timeout_seconds=60,
        recovery_isolation_timeout_seconds=300,
        qualification_settings_sha256=sha(settings),
    )
    if change == "limit":
        descriptor["isolation_timeout_seconds"] = 300
    elif change == "downgrade":
        descriptor.pop("qualification_settings_sha256")
    dump(receipt, descriptor)
    row["qualification_sha256"] = sha(receipt)
    if change == "missing":
        settings.unlink()
    if change:
        with pytest.raises(ValueError, match="Qualification (settings|isolation)"):
            checked_task(root, row)
    else:
        assert checked_task(root, row)[3]["qualification_limits"] == dict(
            test_timeout_seconds=1800,
            observed_isolation_timeout_seconds=60,
            recovery_isolation_timeout_seconds=300,
        )
