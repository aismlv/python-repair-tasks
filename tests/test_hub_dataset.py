import json

import pytest

from hub_dataset import checked_task, safe_member
from workflow import sha


def fixture(root):
    task = root / "evaluator-tasks/task"
    (task / "solution").mkdir(parents=True)
    (task / "tests").mkdir()
    source = root / "provenance/task/source.json"
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(dict(title="A failure", body="Original body")))
    (task / "instruction.md").write_text("A failure\n\nOriginal body")
    (task / "solution/patch.diff").write_text("REFERENCE")
    (task / "tests/test.sh").write_text("git apply - <<'EOF_PATCH'\nTEST PATCH\nEOF_PATCH\n")
    (task / "task.toml").write_text(
        '[metadata.repo2env]\nrepo="owner/repo"\nref="'
        + "a" * 40
        + '"\npipeline="pr_runtime"\nreference="https://github.com/owner/repo/pull/1"\n[metadata.repo2env.pr_runtime]\nfail_to_pass=["failing"]\npass_to_pass=["regression"]\n[metadata.original_source]\nsnapshot_sha256="'
        + sha(source)
        + '"\ninstruction_sha256="'
        + sha(task / "instruction.md")
        + '"\n'
    )
    green = dict(
        parse_status="ok",
        tests_parsed=2,
        f2p_total=1,
        p2p_total=1,
        f2p_passed=1,
        p2p_passed=1,
        resolved=True,
        command_resolved=True,
    )
    results = {
        name: dict(
            script_exit=0,
            details=green
            if name != "nop"
            else dict(green, f2p_passed=0, resolved=False, command_resolved=False),
        )
        for name in ["nop", "oracle", "oracle-repeat"]
    }
    controls = source.parent / "controls.json"
    controls.write_text(
        json.dumps(
            dict(
                task_id="task",
                results=results,
                task_hashes={
                    str(p.relative_to(task)): sha(p) for p in task.rglob("*") if p.is_file()
                },
            )
        )
    )
    from replication_fixtures import write_isolation_proof

    write_isolation_proof(task, controls, source, source.parent / "final-isolation.json")
    return dict(
        instance_id="task",
        repo="owner/repo",
        base_commit="a" * 40,
        task_dir="evaluator-tasks/task",
        source="provenance/task/source.json",
        controls="provenance/task/controls.json",
        controls_sha256=sha(controls),
    )


def test_exports_original_report_and_separates_test_patch(tmp_path):
    row = fixture(tmp_path)
    _, _, _, record = checked_task(tmp_path, row)
    assert record["problem_statement"] == "A failure\n\nOriginal body"
    assert record["test_patch"] == "TEST PATCH\n"
    assert record["patch"] == "REFERENCE"


def test_rejects_task_assets_changed_after_qualification(tmp_path):
    row = fixture(tmp_path)
    (tmp_path / row["task_dir"] / "solution/patch.diff").write_text("tampered")
    with pytest.raises(ValueError, match="assets changed"):
        checked_task(tmp_path, row)


def test_rejects_unqualified_control_and_path_escape(tmp_path):
    row = fixture(tmp_path)
    path = tmp_path / row["controls"]
    data = json.loads(path.read_text())
    data["results"]["nop"]["details"]["f2p_passed"] = 1
    path.write_text(json.dumps(data))
    row["controls_sha256"] = sha(path)
    with pytest.raises(ValueError, match="do not qualify"):
        checked_task(tmp_path, row)
    for name in ["../outside", "/absolute", "a/../../b"]:
        with pytest.raises(ValueError, match="Unsafe"):
            safe_member(tmp_path, name)


def test_export_packages_license_scope_and_verifiable_source_notices(tmp_path, monkeypatch):
    import tarfile
    from types import SimpleNamespace

    import hub_dataset as hd
    import recovery

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    row = fixture(bundle)
    (bundle / "complete.json").write_text(json.dumps(dict(export_complete=True)))
    (bundle / "task-index.jsonl").write_text(json.dumps(row) + "\n")
    (bundle / "provenance/environments.json").write_text('{"images":{}}')
    # Recipe planning has separate integration coverage; isolate license packaging.
    monkeypatch.setattr(recovery, "Bundle", lambda _: SimpleNamespace(environments={}))
    notice = tmp_path / "upstream-license"
    notice.write_text("Upstream copyright and terms")
    licensing = {
        "owner/repo@" + "a" * 40: dict(
            spdx_id="NOASSERTION",
            files=[
                dict(
                    source_path="LICENSE",
                    url="https://example.invalid/pinned/LICENSE",
                    sha256=sha(notice),
                    notice_path=str(notice),
                )
            ],
        )
    }
    release = tmp_path / "release"
    hd.export(bundle, release, licenses=licensing)
    assert hd.verify(release)["verified"]
    record = json.loads((release / "source-notices.json").read_text())["tasks"]["task"]
    assert record["detected_repository_license"] == "NOASSERTION"
    path = record["notices"][0]["archive_member"]
    with tarfile.open(release / "task-assets.tar.gz") as archive:
        assert archive.extractfile(path).read() == notice.read_bytes()
        for name in (
            "LICENSE",
            "THIRD_PARTY_NOTICES.md",
            "source-notices.json",
            "LICENSES/Apache-2.0.txt",
        ):
            assert archive.extractfile(name).read() == (release / name).read_bytes()
    card = (release / "README.md").read_text()
    assert "license_link: LICENSE" in card and "license: apache-2.0" not in card
    (release / "THIRD_PARTY_NOTICES.md").write_text("tampered")
    with pytest.raises(ValueError, match="Release checksum differs"):
        hd.verify(release)


def release_fixture(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import recovery

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    row = fixture(bundle)
    (bundle / "complete.json").write_text(json.dumps(dict(export_complete=True)))
    (bundle / "task-index.jsonl").write_text(
        json.dumps(row) + "\n" + json.dumps(dict(instance_id="excluded")) + "\n"
    )
    (bundle / "provenance/environments.json").write_text('{"images":{}}')
    monkeypatch.setattr(recovery, "Bundle", lambda _: SimpleNamespace(environments={}))
    return bundle


def test_release_exclusions_remove_records_assets_notices_and_recovery_index(tmp_path, monkeypatch):
    import tarfile

    import hub_dataset as hd

    bundle = release_fixture(tmp_path, monkeypatch)
    for prefix in ["evaluator-tasks", "provenance"]:
        excluded = bundle / prefix / "excluded"
        excluded.mkdir(parents=True)
        (excluded / "must-not-ship").write_text("excluded task artifact")
    policy = dict(
        tasks={"excluded": "Requires a historical metadata exception"},
        require_strict_isolation=True,
    )
    release = tmp_path / "release"
    hd.export(bundle, release, exclusions=policy)
    assert hd.verify(release)["tasks"] == 1
    for table in ["tasks", "agent-inputs"]:
        assert [
            json.loads(line)["instance_id"]
            for line in (release / "data" / f"{table}.jsonl").read_text().splitlines()
        ] == ["task"]
    assert set(json.loads((release / "source-notices.json").read_text())["tasks"]) == {"task"}
    assert json.loads((release / "release-exclusions.json").read_text()) == policy
    with tarfile.open(release / "task-assets.tar.gz") as archive:
        assert not any(
            name.startswith(("evaluator-tasks/excluded/", "provenance/excluded/"))
            for name in archive.getnames()
        )
        assert [
            json.loads(line)["instance_id"]
            for line in archive.extractfile("task-index.jsonl").read().splitlines()
        ] == ["task"]
        assert json.load(archive.extractfile("release-exclusions.json")) == policy
    manifest = json.loads((release / "manifest.json").read_text())
    assert (
        manifest["release_exclusions"] == policy["tasks"]
        and manifest["require_strict_isolation"] is True
    )
    (release / "release-exclusions.json").write_text("{}")
    with pytest.raises(ValueError, match="Release checksum differs"):
        hd.verify(release)


@pytest.mark.parametrize(
    "policy,message",
    [
        ({"tasks": {"typo": "reason"}}, "absent"),
        ({"tasks": {"excluded": ""}}, "nonempty reasons"),
    ],
)
def test_release_exclusion_policy_rejects_unknown_ids_and_missing_reasons(
    tmp_path, monkeypatch, policy, message
):
    import hub_dataset as hd

    bundle = release_fixture(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match=message):
        hd.export(bundle, tmp_path / "release", exclusions=policy)


def test_strict_release_policy_rejects_metadata_exception(tmp_path, monkeypatch):
    import hub_dataset as hd

    bundle = release_fixture(tmp_path, monkeypatch)
    original = hd.checked_task

    def checked(*args):
        task, source, control, record = original(*args)
        return task, source, control, dict(record, isolation_status="historical_metadata_exception")

    monkeypatch.setattr(hd, "checked_task", checked)
    with pytest.raises(ValueError, match="requires strict isolation"):
        hd.export(
            bundle,
            tmp_path / "release",
            exclusions=dict(tasks={"excluded": "reason"}, require_strict_isolation=True),
        )


def test_exported_views_use_train_and_default_to_full(tmp_path, monkeypatch):
    from datasets import get_dataset_config_names, get_dataset_split_names, load_dataset

    import hub_dataset as hd

    bundle = release_fixture(tmp_path, monkeypatch)
    release = tmp_path / "release"
    hd.export(bundle, release, exclusions={"tasks": {"excluded": "Fixture exclusion"}})
    assert set(get_dataset_config_names(str(release))) == {"full", "agent_inputs"}
    for name in ["full", "agent_inputs"]:
        assert get_dataset_split_names(str(release), name) == ["train"]
    full = load_dataset(str(release), "full", split="train")
    inputs = load_dataset(str(release), "agent_inputs", split="train")
    default = load_dataset(str(release), split="train")
    assert default.to_list() == full.to_list()
    assert len(full) == len(inputs) == 1
    assert full[0]["patch"] == "REFERENCE"
    assert set(inputs.column_names) == {"instance_id", "repo", "base_commit", "problem_statement"}
    assert inputs[0] == {key: full[0][key] for key in inputs.column_names}
