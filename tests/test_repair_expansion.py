"""Meaningful boundaries for offline selection and async-edit screening."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/repair_tasks"))
import expansion as ex


def diff(old, new, body):
    return f"diff --git a/{old} b/{new}\n--- a/{old}\n+++ b/{new}\n{body}"


def test_base_async_deletion_and_fixed_async_addition_are_both_classified():
    patch = diff("a.py", "a.py", "@@ -1,2 +1,2 @@\n-async def f():\n+def f():\n     return 1\n")
    assert ex.classify(patch, lambda _: "async def f():\n    return 1\n")["status"] == "async_edit"
    reverse = patch.replace("-async def f():\n+def f():", "-def f():\n+async def f():")
    assert ex.classify(reverse, lambda _: "def f():\n    return 1\n")["status"] == "async_edit"


def test_sync_edit_in_async_module_does_not_imply_async_free_execution():
    base = "async def a():\n    pass\n\ndef sync():\n    return 1\n"
    patch = diff("a.py", "a.py", "@@ -4,2 +4,2 @@\n def sync():\n-    return 1\n+    return 2\n")
    assert ex.classify(patch, lambda _: base)["status"] == "synchronous"
    assert "async-free" in ex.classify(patch, lambda _: base)["caveat"]


def test_async_decorators_and_nested_sync_edits_are_async_edits():
    base = "@old\nasync def f():\n    def nested():\n        return 1\n"
    decorator = diff("a.py", "a.py", "@@ -1 +1 @@\n-@old\n+@new\n")
    nested = diff("a.py", "a.py", "@@ -4 +4 @@\n-        return 1\n+        return 2\n")
    assert ex.classify(decorator, lambda _: base)["status"] == "async_edit"
    assert ex.classify(nested, lambda _: base)["status"] == "async_edit"


@pytest.mark.parametrize("base", ["broken(\n", "x=3\n"])
def test_parse_or_context_failure_is_unknown(base):
    patch = diff("a.py", "a.py", "@@ -1 +1 @@\n-x=1\n+x=2\n")
    assert ex.classify(patch, lambda _: base)["status"] == "unknown"


def test_fixed_syntax_error_and_nonpython_only_are_unknown():
    patch = diff("a.py", "a.py", "@@ -1 +1 @@\n-x=1\n+x=(\n")
    assert ex.classify(patch, lambda _: "x=1\n")["status"] == "unknown"
    assert ex.classify(patch.replace("a.py", "a.txt"), lambda _: "x=1\n")["status"] == "unknown"


def test_new_and_deleted_files_and_missing_final_newline():
    patch = "diff --git a/a.py b/a.py\n--- /dev/null\n+++ b/a.py\n@@ -0,0 +1 @@\n+x=1\n"
    assert ex.classify(patch, lambda _: None)["status"] == "synchronous"
    section = (
        "@@ -1 +1 @@\n-x=1\n\\ No newline at end of file\n+x=2\n\\ No newline at end of file\n"
    )
    assert ex.apply_section("x=1", section)[0] == "x=2"
    deletion = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x=1\n"
    assert ex.classify(deletion, lambda _: "x=1\n")["status"] == "synchronous"


def test_fingerprint_preserves_short_lines_order_and_multiplicity():
    patch = diff("a.py", "a.py", "@@ -1 +1 @@\n-x=1\n+x=2\n")
    assert ex.fingerprint("Owner/Repo", patch) == ex.fingerprint(
        "owner/repo", patch.replace("@@ -1 +1 @@", "@@ -8 +8 @@")
    )
    assert ex.fingerprint("o/r", patch) != ex.fingerprint("o/r", patch.replace("+x=2", "+x=3"))
    assert ex.fingerprint("o/r", patch) != ex.fingerprint(
        "o/r", patch.replace("+x=2", "+x=2\n+x=2")
    )


def frozen_fixture(tmp_path):
    import json
    from types import SimpleNamespace

    task = tmp_path / "fixture"
    (task / "environment").mkdir(parents=True)
    (task / "instruction.md").write_text("Exact title\n\nOriginal body")
    (task / "hidden-test.py").write_text("EVALUATOR_ONLY")
    (task / "environment/Dockerfile").write_text("FROM local/fixture\n")
    source = tmp_path / "source.json"
    source.write_text(json.dumps(dict(title="Exact title", body="Original body")))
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
    result = {
        "nop": dict(
            script_exit=0, details=dict(green, f2p_passed=0, resolved=False, command_resolved=False)
        ),
        "oracle": dict(script_exit=0, details=green),
        "oracle-repeat": dict(script_exit=0, details=green),
    }
    control = tmp_path / "controls.json"
    ex.dump(
        control,
        dict(
            task_id="fixture",
            results=result,
            task_hashes={
                str(p.relative_to(task)): ex.sha(p) for p in task.rglob("*") if p.is_file()
            },
        ),
    )
    row = dict(
        instance_id="fixture",
        repo="r/r",
        base_commit="base",
        task_dir=str(task),
        problem_statement=(task / "instruction.md").read_text(),
        patch="SECRET",
        overlap_evidence=[],
        async_classification=dict(status="synchronous"),
        source_snapshot=str(source),
        original_source=dict(snapshot_sha256=ex.sha(source)),
    )
    review = dict(
        instance_id="fixture",
        disposition="eligible",
        controls=str(control),
        family="f",
        intent="bug_fix",
        length_bucket="short_150",
        date_stratum="recent",
        patch_files_bucket="1",
        patch_lines_bucket="1-20",
        size_bucket="5k-30k",
    )
    catalog = tmp_path / "catalog.json"
    reviews = tmp_path / "review.json"
    ex.dump(catalog, dict(candidates=[row]))
    ex.dump(reviews, dict(tasks=[review]))
    return (
        SimpleNamespace(
            catalog=catalog,
            review=reviews,
            size=250,
            validation_repos=["v/v", "w/w"],
            out=tmp_path / "out",
        ),
        row,
        review,
    )


def test_freeze_rejects_label_changes_since_controls(tmp_path):
    args, row, _ = frozen_fixture(tmp_path)
    (Path(row["task_dir"]) / "hidden-test.py").write_text("Changed labels")
    with pytest.raises(ValueError, match="Task changed"):
        ex.freeze(args)
    assert not args.out.exists()


def test_freeze_rejects_remote_source_changes_even_if_task_unchanged(tmp_path):
    args, row, _ = frozen_fixture(tmp_path)
    Path(row["source_snapshot"]).write_text('{"title":"New title","body":"Rewritten"}')
    with pytest.raises(ValueError, match="Original source report changed"):
        ex.freeze(args)
    assert not args.out.exists()


@pytest.mark.parametrize("status", ["async_edit", "unknown"])
def test_freeze_retains_valid_async_and_unclassified_tasks(tmp_path, monkeypatch, status):
    import json
    from types import SimpleNamespace

    args, row, review = frozen_fixture(tmp_path)
    args.validation_repos = []
    row["async_classification"]["status"] = status
    row["overlap_evidence"] = [dict(public_id="historical-comparison")]
    task = Path(row["task_dir"])
    (task / "task.toml").write_text(
        '[metadata.repo2env]\nrepo = "owner/repo"\nref = "base"\n[metadata.original_source]\nsnapshot_sha256="'
        + ex.sha(Path(row["source_snapshot"]))
        + '"\ninstruction_sha256="'
        + ex.sha(task / "instruction.md")
        + '"\n'
    )
    row["repo"] = "owner/repo"
    row["base_commit"] = "base"
    row["patch"] = diff("lib.py", "lib.py", "@@ -1 +1 @@\n-old_behavior()\n+new_behavior()\n")
    row["repair_fingerprint"] = ex.fingerprint(row["repo"], row["patch"])
    (task / "solution").mkdir()
    (task / "solution/patch.diff").write_text(row["patch"])
    old_control = Path(review["controls"])
    control = json.loads(old_control.read_text())
    control_path = tmp_path / "control-receipt/controls.json"
    review["controls"] = str(control_path)
    ex.dump(args.review, dict(tasks=[review]))
    control["task_hashes"] = {
        str(p.relative_to(task)): ex.sha(p) for p in task.rglob("*") if p.is_file()
    }
    from replication_fixtures import (
        BOOTSTRAP_IMAGE,
        TASK_IMAGE,
        environment_inventory,
        write_isolation_proof,
    )

    control["image_id"] = TASK_IMAGE
    ex.dump(control_path, control)
    write_isolation_proof(
        task,
        control_path,
        Path(row["source_snapshot"]),
        control_path.parent / "source-isolation.json",
    )
    env = environment_inventory(tmp_path / "recipes")
    review_doc = json.loads(args.review.read_text())
    review_doc["provenance"] = {"environments": {"path": str(env), "sha256": ex.sha(env)}}
    ex.dump(args.review, review_doc)
    ex.dump(args.catalog, dict(candidates=[row]))

    def docker(command, **kw):
        digest = BOOTSTRAP_IMAGE if command[-1] == "local/fixture" else TASK_IMAGE
        return SimpleNamespace(stdout=json.dumps([{"Id": digest}]))

    monkeypatch.setattr(ex, "command", docker)
    ex.freeze(args)
    records = [json.loads(x) for x in (args.out / "training-inputs.jsonl").read_text().splitlines()]
    assert len(records) == 1 and records[0]["instance_id"] == row["instance_id"]
    from recovery import Bundle

    assert len(Bundle(args.out).plan("local/fixture")) == 2


def test_python_binary_diff_cannot_be_hidden_by_another_sync_file():
    patch = (
        diff("a.py", "a.py", "@@ -1 +1 @@\n-x=1\n+x=2\n")
        + "diff --git a/b.py b/b.py\nBinary files a/b.py and b/b.py differ\n"
    )
    assert ex.classify(patch, lambda _: "x=1\n")["status"] == "unknown"


def test_timeout_keeps_actual_partial_logs(tmp_path, monkeypatch):
    import subprocess

    import workflow

    def expired(*a, **kw):
        raise subprocess.TimeoutExpired(
            "fixture", 3, output=b"partial stdout", stderr=b"partial stderr"
        )

    monkeypatch.setattr(workflow.subprocess, "run", expired)
    log = tmp_path / "timeout.log"
    with pytest.raises(subprocess.TimeoutExpired):
        workflow.command(["fixture"], log=log, timeout=3)
    assert "partial stdout" in log.read_text() and "partial stderr" in log.read_text()


def test_freeze_never_exports_modified_candidate_report(tmp_path):
    args, row, _ = frozen_fixture(tmp_path)
    row["problem_statement"] = "SECRET EVALUATOR ANSWER"
    ex.dump(args.catalog, dict(candidates=[row]))
    with pytest.raises(ValueError, match="Candidate report differs"):
        ex.freeze(args)
    assert not args.out.exists()


def test_type_stub_async_edits_are_checked_too():
    patch = diff("a.pyi", "a.pyi", "@@ -1 +1 @@\n-async def f(): ...\n+async def g(): ...\n")
    assert ex.classify(patch, lambda _: "async def f(): ...\n")["status"] == "async_edit"


def test_identical_source_settings_cannot_reuse_an_image_alias_for_different_bytes():
    import workflow

    name = "local/repair-repo:source-lock-recipe-arm64"
    a = workflow.immutable_image_tag(name, "sha256:" + "a" * 64)
    b = workflow.immutable_image_tag(name, "sha256:" + "b" * 64)
    assert a != b
    assert a.endswith("a" * 64) and b.endswith("b" * 64)
    with pytest.raises(ValueError, match="complete Docker image ID"):
        workflow.immutable_image_tag(name, "sha256:abbreviated")
