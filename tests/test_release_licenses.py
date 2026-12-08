"""Notice provenance is collected from Git objects, never executed source."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from release_licenses import collect
from test_release_bundle import fresh_task as fresh_task
from workflow import dump, sha


def git(root, *args):
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            "-c",
            "user.name=Release Test",
            "-c",
            "user.email=release-test@example.invalid",
            *args,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def commit(root, files, message, remove=()):
    for name in remove:
        (root / name).unlink()
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    git(root, "init", "-q", "--template=")
    return root


def license_inputs(tmp_path, repository, repo, base, merge=None):
    bundle = tmp_path / "bundle"
    task = bundle / "evaluator-tasks/task"
    (task / "solution").mkdir(parents=True)
    (task / "tests").mkdir()
    (task / "solution/patch.diff").write_text(
        "diff --git a/src/package/module.py b/src/package/module.py\n"
    )
    (task / "tests/test.sh").write_text(
        "diff --git a/tests/test_module.py b/tests/test_module.py\n"
    )
    source = bundle / "provenance/task/source.json"
    dump(source, dict(merge_commit_sha=merge))
    row = dict(
        instance_id="task",
        repo=repo,
        base_commit=base,
        task_dir="evaluator-tasks/task",
        source="provenance/task/source.json",
    )
    (bundle / "task-index.jsonl").write_text(json.dumps(row) + "\n")
    checkouts = tmp_path / "checkouts.json"
    dump(checkouts, {repo: str(repository)})
    review = tmp_path / "review.json"
    dump(
        review,
        dict(
            repositories_reviewed=[
                dict(
                    repo=repo,
                    repository_terms="Fixture source terms",
                    conditions_and_scope="Retain exact attribution and component notices",
                )
            ]
        ),
    )
    old = tmp_path / "old-licenses.json"
    dump(old, {repo + "@" + base: dict(spdx_id="MIT")})
    return bundle, checkouts, review, old


def test_collect_uses_exact_base_not_checkout_head_and_retains_affected_headers(
    tmp_path, repository
):
    header = "# Copyright Exact Base Author\n# SPDX-License-Identifier: MIT\nVALUE = 1\n"
    base = commit(
        repository,
        {
            "LICENSE": "Exact base root notice\n",
            "AUTHORS": "Exact base authors\n",
            "src/package/LICENSE": "Exact base component notice\n",
            "src/package/module.py": header,
            "tests/test_module.py": "# Copyright Test Author\n# SPDX-License-Identifier: MIT\n",
            "unrelated/LICENSE": "Unrelated nested notice\n",
            "LICENSES/MIT.txt": "Standard text at the exact base\n",
            "pyproject.toml": '[project]\nlicense = "MIT"\n',
        },
        "base",
    )
    commit(
        repository,
        {
            "LICENSE": "Later checkout notice\n",
            "src/package/module.py": "# Copyright Later Author\n",
        },
        "later head",
    )
    args = license_inputs(tmp_path, repository, "owner/repo", base)
    out = tmp_path / "licenses"
    collect(*args, out)
    record = json.loads((out / "licenses.json").read_text())["task"]
    notices = {item["source_path"]: item for item in record["files"]}
    assert Path(notices["LICENSE"]["notice_path"]).read_text() == "Exact base root notice\n"
    assert notices["LICENSE"]["url"].endswith("/" + base + "/LICENSE")
    assert notices["LICENSE"]["evidence_role"] == "exact-base notice"
    assert Path(notices["src/package/module.py#L1-L100"]["notice_path"]).read_text() == header
    assert notices["src/package/module.py#L1-L100"]["evidence_role"].startswith(
        "exact-base affected-file header"
    )
    assert {
        "AUTHORS",
        "src/package/LICENSE",
        "tests/test_module.py#L1-L100",
        "LICENSES/MIT.txt",
        "pyproject.toml",
    } <= set(notices)
    assert "unrelated/LICENSE" not in notices
    assert set(record["components"]["source_and_test_changes"]["affected_header_evidence"]) == {
        "src/package/module.py",
        "tests/test_module.py",
    }
    assert all(sha(item["notice_path"]) == item["sha256"] for item in record["files"])


def test_collect_retains_source_merge_notice_alongside_exact_base(tmp_path, repository):
    base = commit(
        repository, {"LICENSE": "Base copyright\n", "src/package/module.py": "VALUE=1\n"}, "base"
    )
    merge = commit(
        repository,
        {"LICENSE": "Merge copyright with contributor\n", "NOTICE": "Notice added at merge\n"},
        "source merge",
    )
    commit(
        repository,
        {"LICENSE": "Unrelated future notice\n", "NOTICE": "Unrelated future attribution\n"},
        "later head",
    )
    args = license_inputs(tmp_path, repository, "owner/repo", base, merge)
    out = tmp_path / "licenses"
    collect(*args, out)
    notices = json.loads((out / "licenses.json").read_text())["task"]["files"]
    evidence = {(item["source_path"], item["evidence_role"]): item for item in notices}
    assert (
        Path(evidence[("LICENSE", "exact-base notice")]["notice_path"]).read_text()
        == "Base copyright\n"
    )
    role = "source-merge changed notice; base notice retained too"
    for name, expected in [
        ("LICENSE", "Merge copyright with contributor\n"),
        ("NOTICE", "Notice added at merge\n"),
    ]:
        item = evidence[(name, role)]
        assert (
            Path(item["notice_path"]).read_text() == expected and "/" + merge + "/" in item["url"]
        )
    assert not any("Unrelated future" in Path(item["notice_path"]).read_text() for item in notices)


def test_inflect_spdx_migration_preserves_preceding_notice_and_exact_base_provenance(
    tmp_path, repository
):
    preceding = commit(
        repository,
        {
            "LICENSE": "Full historical MIT copyright and permission text\n",
            "src/package/module.py": "# Copyright Exact Contributor\nVALUE=1\n",
        },
        "full notice",
    )
    removal = commit(
        repository,
        {"pyproject.toml": '[project]\nlicense = "MIT"\n'},
        "SPDX migration",
        remove=["LICENSE"],
    )
    commit(
        repository,
        {"pyproject.toml": '[project]\nlicense = "Apache-2.0"\n'},
        "later unrelated declaration",
    )
    args = license_inputs(tmp_path, repository, "jaraco/inflect", removal)
    out = tmp_path / "licenses"
    collect(*args, out)
    record = json.loads((out / "licenses.json").read_text())["task"]
    notices = {item["source_path"]: item for item in record["files"]}
    historical = notices["LICENSE (preceding SPDX-only migration)"]
    assert (
        Path(historical["notice_path"]).read_text()
        == "Full historical MIT copyright and permission text\n"
    )
    assert historical["url"].endswith("/" + preceding + "/LICENSE")
    assert (
        Path(notices["pyproject.toml"]["notice_path"]).read_text() == '[project]\nlicense = "MIT"\n'
    )
    provenance = record["components"]["supplemental_notice_provenance"]
    assert (
        provenance[0]["removal_commit"] == removal and provenance[0]["notice_commit"] == preceding
    )
    assert provenance[0]["kind"] == "SPDX-only migration"
    assert "src/package/module.py#L1-L100" in notices


def test_inflect_non_mit_declaration_cannot_claim_mit_migration(tmp_path, repository):
    commit(repository, {"LICENSE": "Historical notice\n"}, "full notice")
    base = commit(
        repository,
        {"pyproject.toml": '[project]\nlicense = "Apache-2.0"\n'},
        "different terms",
        remove=["LICENSE"],
    )
    args = license_inputs(tmp_path, repository, "jaraco/inflect", base)
    with pytest.raises(ValueError, match="declaration is not MIT"):
        collect(*args, tmp_path / "licenses")


@pytest.fixture
def export_inputs(tmp_path, monkeypatch):
    import recovery
    from test_hub_dataset import fixture

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    row = fixture(bundle)
    policy = dict(
        tasks={"excluded": "Pre-applied release exclusion"}, require_strict_isolation=True
    )
    dump(bundle / "complete.json", dict(export_complete=True, exclusions_applied=["excluded"]))
    dump(bundle / "release-exclusions.json", policy)
    (bundle / "task-index.jsonl").write_text(json.dumps(row) + "\n")
    dump(bundle / "provenance/environments.json", dict(images={}))
    monkeypatch.setattr(recovery, "Bundle", lambda path: SimpleNamespace(environments={}))
    notice = tmp_path / "source-notice"
    notice.write_text("Exact source copyright\n")
    standard = tmp_path / "MIT.txt"
    standard.write_text("Supplemental standard MIT license text\n")
    licenses = {
        "task": dict(
            spdx_id="MIT",
            files=[
                dict(
                    source_path="LICENSE",
                    url="https://example.invalid/pinned/LICENSE",
                    sha256=sha(notice),
                    notice_path=str(notice),
                    evidence_role="exact-base notice",
                )
            ],
            components=dict(repository_terms="MIT"),
        ),
        "__standard_license_texts__": [
            dict(
                name="MIT",
                path=str(standard),
                sha256=sha(standard),
                url="https://example.invalid/licenses/MIT",
            )
        ],
    }
    return bundle, policy, licenses


def test_export_retains_preapplied_policy_component_notices_and_supplemental_texts(
    export_inputs, tmp_path
):
    import tarfile

    import hub_dataset as hd

    bundle, policy, licenses = export_inputs
    out = tmp_path / "release"
    hd.export(bundle, out, licenses=licenses, exclusions=policy)
    assert hd.verify(out)["tasks"] == 1
    assert json.loads((out / "release-exclusions.json").read_text()) == policy
    index = json.loads((out / "license-texts.json").read_text())
    entry = index["licenses"][0]
    assert entry["archive_member"] == "LICENSES/MIT.txt" and entry["sha256"] == sha(
        out / "LICENSES/MIT.txt"
    )
    assert "supplement" in index["role"]
    notices = json.loads((out / "source-notices.json").read_text())["tasks"]["task"]
    assert (
        notices["components"]["repository_terms"] == "MIT"
        and notices["notices"][0]["evidence_role"] == "exact-base notice"
    )
    with tarfile.open(out / "task-assets.tar.gz") as archive:
        assert (
            archive.extractfile("LICENSES/MIT.txt").read()
            == (out / "LICENSES/MIT.txt").read_bytes()
        )
        assert json.load(archive.extractfile("release-exclusions.json")) == policy
        assert [
            json.loads(line)["instance_id"]
            for line in archive.extractfile("task-index.jsonl").read().splitlines()
        ] == ["task"]


def test_export_refuses_unrecorded_preapplied_exclusion(export_inputs, tmp_path):
    import hub_dataset as hd

    bundle, policy, licenses = export_inputs
    dump(bundle / "complete.json", dict(export_complete=True, exclusions_applied=[]))
    with pytest.raises(ValueError, match="absent from frozen bundle"):
        hd.export(bundle, tmp_path / "release", licenses=licenses, exclusions=policy)


def test_publisher_allows_supplemental_licensing_documents(export_inputs, tmp_path, monkeypatch):
    import httpx
    import huggingface_hub
    from huggingface_hub.errors import RepositoryNotFoundError

    import hub_dataset as hd

    bundle, policy, licenses = export_inputs
    release = tmp_path / "release"
    hd.export(bundle, release, licenses=licenses, exclusions=policy)
    remote = dict(head=None)
    uploads = []

    class API:
        def repo_info(self, **kwargs):
            if remote["head"] is None:
                raise RepositoryNotFoundError(
                    "not created",
                    response=httpx.Response(
                        404, request=httpx.Request("GET", "https://example.invalid")
                    ),
                )
            return SimpleNamespace(sha=remote["head"], private=False)

        def create_repo(self, **kwargs):
            assert kwargs["private"] is False
            remote["head"] = "initial"

        def list_repo_files(self, **kwargs):
            return [".gitattributes"]

        def upload_folder(self, **kwargs):
            uploads.append(kwargs)
            return SimpleNamespace(oid="release")

    monkeypatch.setattr(huggingface_hub, "HfApi", API)
    monkeypatch.setattr(
        hd,
        "verify_remote",
        lambda folder, repo, revision, *, private: dict(
            download_verified=True, revision=revision, private=private
        ),
    )
    assert hd.publish(release, "owner/tasks", public=True)["download_verified"]
    patterns = set(uploads[0]["allow_patterns"])
    assert {
        "LICENSES/Apache-2.0.txt",
        "license-texts.json",
        "source-notices.json",
        "release-exclusions.json",
    } <= patterns
    assert patterns == set(json.loads((release / "checksums.json").read_text())) | {
        "checksums.json"
    }


# Reuse the bound synthetic fresh task; no repository code is executed.


def test_recovery_rejects_empty_tampered_qualification_before_commands(
    fresh_task, tmp_path, monkeypatch
):
    import recovery

    root, row, receipt, _ = fresh_task
    receipt.write_text("{}")
    (root / "task-index.jsonl").write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(recovery, "Bundle", lambda path: SimpleNamespace(root=root))
    monkeypatch.setattr(
        recovery,
        "command",
        lambda *args, **kwargs: pytest.fail("Tampered receipt must stop before commands"),
    )
    with pytest.raises(ValueError, match="[Qq]ualification"):
        recovery.recover(root, "task", tmp_path / "recovered")


def test_inflect_exact_base_notice_has_no_stale_multi_base_migration_claim(tmp_path, repository):
    base = commit(
        repository,
        {
            "LICENSE": "Full MIT copyright and permission notice\n",
            "src/package/module.py": "# Copyright Exact Contributor\nVALUE=1\n",
            "pyproject.toml": '[project]\nlicense = "MIT"\n',
        },
        "base with current notice",
    )
    args = license_inputs(tmp_path, repository, "jaraco/inflect", base)
    review_path = args[2]
    review = json.loads(review_path.read_text())
    review["repositories_reviewed"][0]["conditions_and_scope"] = (
        "Six selected bases need their full notice recovered before publication."
    )
    dump(review_path, review)
    out = tmp_path / "licenses"
    collect(*args, out)
    record = json.loads((out / "licenses.json").read_text())["task"]
    scope = record["components"]["scope_notes"]
    assert "at this exact base" in scope and "Full MIT license notice" in scope
    assert "Six" not in scope and "before publication" not in scope
    assert not record["components"]["supplemental_notice_provenance"]
    assert any(
        item["source_path"] == "LICENSE" and item["evidence_role"] == "exact-base notice"
        for item in record["files"]
    )
