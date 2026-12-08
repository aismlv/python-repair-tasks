"""Legacy author formatting must not hide unreachable or future Git objects."""

import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/repair_tasks"))
from isolation import LEGACY_FORMAT_COMMITS, fsck_qualifies


def legacy_receipt():
    commits = sorted(LEGACY_FORMAT_COMMITS["pallets/werkzeug"])
    return dict(
        fsck=dict(exit_code=0, stdout="", stderr=""),
        raw_fsck=dict(
            exit_code=4,
            stdout="",
            stderr="\n".join(
                f"error in commit {sha}: missingSpaceBeforeEmail: invalid author/committer line - missing space before email"
                for sha in commits
            ),
        ),
        fsck_metadata_exceptions=commits,
        fsck_exception_ancestry={sha: dict(exit_code=0, stdout="", stderr="") for sha in commits},
    )


def test_exact_known_ancestor_metadata_errors_preserve_a_successful_reachability_check():
    assert fsck_qualifies(legacy_receipt(), "pallets/werkzeug")
    assert fsck_qualifies(dict(fsck=dict(exit_code=0, stdout="", stderr="")), "another/repository")


@pytest.mark.parametrize(
    "failure",
    [
        "repo",
        "unknown_commit",
        "new_error",
        "unreachable",
        "not_ancestor",
        "missing_ancestry",
        "failed_effective",
        "effective_warning",
        "raw_unreachable",
    ],
)
def test_metadata_exception_cannot_bypass_other_git_integrity_or_reachability_failures(failure):
    record = deepcopy(legacy_receipt())
    repo = "pallets/werkzeug"
    sha = record["fsck_metadata_exceptions"][0]
    if failure == "repo":
        repo = "another/repository"
    elif failure == "unknown_commit":
        record["raw_fsck"]["stderr"] = record["raw_fsck"]["stderr"].replace(sha, "0" * 40)
    elif failure == "new_error":
        record["raw_fsck"]["stderr"] += "\nerror: missing tree object"
    elif failure == "unreachable":
        record["fsck"]["stdout"] = "unreachable commit future"
    elif failure == "not_ancestor":
        record["fsck_exception_ancestry"][sha]["exit_code"] = 1
    elif failure == "missing_ancestry":
        del record["fsck_exception_ancestry"][sha]
    elif failure == "failed_effective":
        record["fsck"]["exit_code"] = 4
    elif failure == "effective_warning":
        record["fsck"]["stderr"] = "warning: other malformed commit"
    else:
        record["raw_fsck"]["stdout"] = "unreachable commit future"
    assert not fsck_qualifies(record, repo)
