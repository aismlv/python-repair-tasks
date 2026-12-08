import json
from types import SimpleNamespace

import pytest

import workflow
from hub_dataset import checked_task
from test_hub_dataset import fixture
from test_repair_tasks import paired_controls
from workflow import controls_qualify


@pytest.mark.parametrize("change", ["f2p", "p2p", "resolved", "untracked", "totals", "negative"])
def test_claimed_success_cannot_override_contradictory_counters(change):
    results = paired_controls()
    d = results["oracle"]["details"]
    if change == "f2p":
        d["f2p_passed"] = 0
    elif change == "p2p":
        d["p2p_passed"] = 0
    elif change == "resolved":
        d["resolved"] = False
    elif change == "untracked":
        d["untracked_failed_count"] = 1
    elif change == "totals":
        d["f2p_total"] += 1
        d["f2p_passed"] += 1
        d["tests_parsed"] += 1
    else:
        d["f2p_passed"] = -1
    assert not controls_qualify(results)


def test_completed_control_output_is_immutable(tmp_path):
    out = tmp_path / "completed"
    out.mkdir()
    (out / "controls.json").write_text("completed")
    (out / "artifact-index.json").write_text("original")
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    with pytest.raises(FileExistsError):
        workflow.controls(SimpleNamespace(out=out))
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before


def test_missing_or_mismatched_isolation_cannot_export(tmp_path):
    row = fixture(tmp_path)
    proof = tmp_path / "provenance/task/final-isolation.json"
    data = json.loads(proof.read_text())
    data["image_id"] = "sha256:other"
    proof.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="identity/hash/image"):
        checked_task(tmp_path, row)
    proof.unlink()
    with pytest.raises(ValueError, match="Missing source-isolation"):
        checked_task(tmp_path, row)


def test_instruction_provenance_hash_is_checked(tmp_path):
    row = fixture(tmp_path)
    task = tmp_path / row["task_dir"]
    p = task / "task.toml"
    text = p.read_text()
    import re

    p.write_text(re.sub(r'instruction_sha256="[a-f0-9]+"', 'instruction_sha256="wrong"', text))
    control = tmp_path / row["controls"]
    data = json.loads(control.read_text())
    data["task_hashes"]["task.toml"] = workflow.sha(p)
    control.write_text(json.dumps(data))
    row["controls_sha256"] = workflow.sha(control)
    proof = tmp_path / "provenance/task/final-isolation.json"
    data = json.loads(proof.read_text())
    data["task_hashes"]["task.toml"] = workflow.sha(p)
    data["controls_sha256"] = row["controls_sha256"]
    proof.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Instruction hash"):
        checked_task(tmp_path, row)


def test_expected_extra_base_failures_do_not_invalidate_clean_oracle():
    results = paired_controls()
    results["nop"]["details"]["untracked_failed_count"] = 1
    assert controls_qualify(results)


@pytest.mark.parametrize("field,value", [("exit_code", 7), ("stderr", "probe failed")])
def test_isolation_process_failure_cannot_claim_strict_pass(tmp_path, field, value):
    row = fixture(tmp_path)
    proof = tmp_path / "provenance/task/final-isolation.json"
    data = json.loads(proof.read_text())
    data[field] = value
    proof.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Source isolation failed"):
        checked_task(tmp_path, row)


def test_batch_requires_modules_before_starting_work(tmp_path):
    from expansion import batch

    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps(dict(jobs=[dict(name="missing-modules")])))
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="explicit import modules"):
        batch(SimpleNamespace(jobs=jobs, out=out))
    assert not out.exists()


def test_recovery_isolation_timeouts_preserve_originals_and_validate_override():
    from recovery import recovery_timeouts

    old = dict(test_timeout_seconds=1800, isolation_timeout_seconds=60)
    assert recovery_timeouts(old) == (1800, 60)
    current = dict(old, recovery_isolation_timeout_seconds=300)
    assert recovery_timeouts(current) == (1800, 300)
    for key in current:
        for invalid in (False, 0, -1, "30"):
            with pytest.raises(ValueError, match="positive integers"):
                recovery_timeouts(dict(current, **{key: invalid}))


@pytest.mark.parametrize(
    "platform,modules,expected_error",
    [
        ("linux/amd64", ["library.sub", "library", "library"], None),
        ("linux/arm64", ["library", "library.sub"], "platform"),
        ("linux/amd64", ["library", "other"], "import scope"),
    ],
)
def test_cached_verification_binds_platform_and_imports(
    tmp_path, monkeypatch, platform, modules, expected_error
):
    import expansion
    import isolation

    task = tmp_path / "run/primary/tasks/task"
    task.mkdir(parents=True)
    (task / "task.toml").write_text(
        '[metadata.original_source]\ngenerated_task="original"\n[metadata.repo2env]\n'
    )
    out = tmp_path / "checks"
    control = out / "task/controls.json"
    workflow.dump(control, dict(task_id="task", target_platform="linux/amd64", qualified=True))
    proof = out / "task/source-isolation.json"
    workflow.dump(proof, {})
    before = (control.read_bytes(), proof.read_bytes())
    monkeypatch.setattr(
        isolation, "validate_receipt", lambda *args: dict(modules=["library", "library.sub"])
    )
    monkeypatch.setattr(
        expansion, "controls", lambda args: pytest.fail("Cached controls must be preserved")
    )
    args = SimpleNamespace(run=tmp_path / "run", out=out, platform=platform, module=modules)
    if expected_error:
        with pytest.raises(ValueError, match=expected_error):
            expansion.verify(args)
        assert not (out / "summary.json").exists()
    else:
        assert expansion.verify(args)["qualified"] == 1
    assert (control.read_bytes(), proof.read_bytes()) == before


def test_batch_uses_image_platform_and_records_job_and_task_failures(tmp_path, monkeypatch):
    import expansion

    image = tmp_path / "image.json"
    workflow.dump(image, dict(platform="linux/amd64"))
    job = dict(catalog="unused.json", image=str(image), modules=["library"])
    jobs = tmp_path / "jobs.json"
    workflow.dump(
        jobs,
        dict(
            jobs=[
                dict(job, name="wrong", platform="linux/arm64"),
                dict(job, name="failed"),
                dict(job, name="passed", platform="linux/amd64"),
            ]
        ),
    )
    mined = []
    verified = []
    monkeypatch.setattr(expansion, "mine", lambda args: mined.append(args.out.name))

    def verify(args):
        verified.append((args.run.name, args.platform))
        passed = args.run.name == "passed"
        return dict(tasks=[dict(task_id="task", qualified=passed)], qualified=int(passed))

    monkeypatch.setattr(expansion, "verify", verify)
    out = tmp_path / "batch"
    with pytest.raises(RuntimeError, match="batch jobs failed"):
        expansion.batch(SimpleNamespace(jobs=jobs, out=out, controls=tmp_path / "checks"))
    assert mined == ["failed", "passed"]
    assert verified == [("failed", "linux/amd64"), ("passed", "linux/amd64")]
    wrong, failed, passed = json.loads((out / "status.json").read_text())
    assert not wrong["completed"] and "platform" in wrong["error"]
    assert (
        not failed["completed"] and failed["failed_tasks"] == ["task"] and failed["qualified"] == 0
    )
    assert passed["completed"] and passed["qualified"] == passed["attempted"] == 1
