"""Dataset boundary checks: labels, contamination and verifier failures."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

path = Path(__file__).resolve().parents[1] / "scripts/repair_tasks/workflow.py"
spec = importlib.util.spec_from_file_location("repair_workflow", path)
workflow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workflow)


def test_export_index_covers_nested_control_indices(tmp_path):
    controls = tmp_path / "provenance" / "controls"
    controls.mkdir(parents=True)
    (controls / "result.json").write_text('{"qualified":true}')
    workflow.index(controls)
    workflow.index(tmp_path)
    entries = json.loads((tmp_path / "artifact-index.json").read_text())
    assert entries["provenance/controls/artifact-index.json"] == workflow.sha(
        controls / "artifact-index.json"
    )
    assert "artifact-index.json" not in entries
    (controls / "artifact-index.json").write_text("{}")
    assert entries["provenance/controls/artifact-index.json"] != workflow.sha(
        controls / "artifact-index.json"
    )


def paired_controls():
    green = dict(
        parse_status="ok",
        tests_parsed=4,
        f2p_total=1,
        p2p_total=3,
        f2p_passed=1,
        p2p_passed=3,
        resolved=True,
        command_resolved=True,
    )
    red = dict(green, f2p_passed=0, resolved=False, command_resolved=False)
    return {
        "nop": dict(script_exit=0, details=red),
        "oracle": dict(script_exit=0, details=dict(green)),
        "oracle-repeat": dict(script_exit=0, details=dict(green)),
    }


@pytest.mark.parametrize(
    "change", ["missing", "unparsed", "no_regression_guard", "passes_unchanged", "repeat_fails"]
)
def test_environment_and_repeat_failures_never_qualify(change):
    results = paired_controls()
    assert workflow.controls_qualify(results)
    if change == "missing":
        results["nop"]["details"] = None
    elif change == "unparsed":
        results["nop"]["details"]["parse_status"] = "fallback_exitcode"
    elif change == "no_regression_guard":
        results["nop"]["details"]["p2p_total"] = 0
    elif change == "passes_unchanged":
        results["nop"]["details"]["f2p_passed"] = 1
    else:
        results["oracle-repeat"]["details"]["command_resolved"] = False
    assert not workflow.controls_qualify(results)


def test_overlap_screen_uses_all_public_rows_case_insensitively():
    patch = "diff --git a/lib/core.py b/lib/core.py\n-old_behavior(value)\n+new_behavior(value)\n"
    row = dict(
        instance_id="held-out",
        repo="Owner/Repo",
        base_commit="old",
        patch=patch,
        problem_statement="A long description of a behavioral bug.",
    )
    candidate = dict(row, instance_id="new", repo="owner/repo", base_commit="different")
    overlaps = workflow.leakage(candidate, [row])
    assert overlaps[0]["public_id"] == "held-out"
    assert "same_patch" in overlaps[0]["reasons"]
    assert "similar_issue" in overlaps[0]["reasons"]
    assert workflow.leakage(dict(candidate, repo="other/repo"), [row]) == []


def test_pr_commit_family_ignores_blob_hash_lengths_and_base_commits():
    patch = "diff --git a/lib/core.py b/lib/core.py\nindex abcdef0..deadbee 100644\n-old_behavior(value)\n+new_behavior(value)\n"
    pr = dict(repo="Owner/Repo", base_commit="a", patch=patch)
    commit = dict(
        repo="owner/repo",
        base_commit="b",
        patch=patch.replace("abcdef0..deadbee", "abcdef012345..deadbeef12345"),
    )
    assert workflow.repair_fingerprint(pr) == workflow.repair_fingerprint(commit)


def test_export_only_agent_allowlist_and_rejects_changed_task(tmp_path):
    task = tmp_path / "task"
    task.mkdir()
    (task / "instruction.md").write_text("The observed result is wrong.")
    (task / "hidden-test.py").write_text("EVALUATOR ONLY")
    (task / "environment").mkdir()
    (task / "environment/Dockerfile").write_text("FROM local/test:fixture\n")
    hashes = {str(p.relative_to(task)): workflow.sha(p) for p in task.rglob("*") if p.is_file()}
    control = tmp_path / "control.json"
    workflow.dump(control, dict(task_id="task", results=paired_controls(), task_hashes=hashes))
    row = dict(
        instance_id="task",
        repo="example/repo",
        base_commit="abc",
        task_dir=str(task),
        problem_statement="The observed result is wrong.",
        patch="SECRET REFERENCE PATCH",
        reference="https://github.com/example/repo/pull/9",
        public_overlap=[],
        fail_to_pass=["SECRET_HIDDEN_TEST"],
        pass_to_pass=["regression"],
    )
    candidates = tmp_path / "candidates.json"
    workflow.dump(candidates, dict(candidates=[row], comparison_corpus_sha256="public-hash"))
    review = tmp_path / "review.json"
    workflow.dump(
        review,
        dict(
            tasks=[
                dict(
                    instance_id="task", disposition="accept", family="family", controls=str(control)
                )
            ]
        ),
    )
    args = SimpleNamespace(candidates=candidates, review=review, out=tmp_path / "export")
    workflow.export(args)
    agent = json.loads((args.out / "agent-inputs.jsonl").read_text())
    assert set(agent) == {"instance_id", "repo", "base_commit", "problem_statement"}
    assert "SECRET" not in json.dumps(agent)
    (task / "hidden-test.py").write_text("CHANGED AFTER CHECK")
    args.out = tmp_path / "changed"
    with pytest.raises(ValueError, match="changed since validation"):
        workflow.export(args)


def test_public_unified_diff_without_git_headers_is_screened():
    patch = "--- a/package/core.py\n+++ b/package/core.py\n@@ -1,1 +1,1 @@\n-old_behavior(value)\n+new_behavior(value)\n"
    row = dict(
        instance_id="public",
        repo="example/repo",
        base_commit="old",
        patch=patch,
        problem_statement="Original report",
    )
    candidate = dict(row, base_commit="new", problem_statement="A different report")
    assert workflow.patch_features(patch)[0] == {"package/core.py"}
    assert (
        "overlapping_patch_lines_manual_review_required"
        in workflow.leakage(candidate, [row])[0]["reasons"]
    )


def test_original_source_preserves_instructions_code_links_and_crlf(monkeypatch):
    monkeypatch.syspath_prepend(str(path.parent))
    from original import source_text

    body = "Keep this implementation hint.\r\n```python\r\nreplace_this()\r\n```\r\n<!-- template -->\r\nFixes #42\r\n"
    text, mode = source_text(dict(title="Original title", body=body))
    assert text.encode() == ("Original title\n\n" + body).encode()
    assert mode == "pr_title_body"
    message = "fix: title\n\nOriginal commit details\n"
    assert source_text({"commit": {"message": message}}) == (message, "commit_message")
