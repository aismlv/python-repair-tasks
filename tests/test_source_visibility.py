"""Authenticated GitHub access never establishes public-source permissions."""

import json
from types import SimpleNamespace

import pytest

import expansion as ex


@pytest.fixture
def inspect_source(tmp_path, monkeypatch):
    discovery = tmp_path / "discovery.json"
    ex.dump(
        discovery,
        dict(
            candidates=[
                dict(
                    repo="owner/repo",
                    number=1,
                    stratum="recent",
                    url="https://github.com/owner/repo/pull/1",
                )
            ],
            strata=[["recent", "2020-01-01", "2030-01-01", 1]],
        ),
    )
    args = SimpleNamespace(
        discovery=discovery,
        comparison_corpus=None,
        sources=tmp_path / "sources",
        out=tmp_path / "inspection",
    )
    calls = []

    def inspect(repository):
        source = dict(
            title="Fix normalization",
            body="Original report",
            state="closed",
            merged_at="2024-01-01T00:00:00Z",
            draft=False,
            html_url="https://github.com/owner/repo/pull/1",
            base=dict(ref="main", sha="a" * 40, repo=repository),
            head=dict(sha="b" * 40),
        )
        monkeypatch.setattr(ex, "gh_json", lambda endpoint: source)
        patch = "diff --git a/src/library.py b/src/library.py\n--- a/src/library.py\n+++ b/src/library.py\n@@ -1 +1 @@\n-x=1\n+x=2\n"
        patch += "diff --git a/tests/test_library.py b/tests/test_library.py\n--- a/tests/test_library.py\n+++ b/tests/test_library.py\n@@ -1 +1 @@\n-assert x == 1\n+assert x == 2\n"

        def command(argv, **kwargs):
            calls.append(argv)
            return SimpleNamespace(stdout=patch if argv[0] == "gh" else "x=1\n")

        monkeypatch.setattr(ex, "command", command)
        ex.inspect_discovery(args)
        return json.loads((args.out / "catalog.json").read_text())["candidates"][0], calls, args

    return inspect


@pytest.mark.parametrize(
    "repository",
    [
        {"private": True, "visibility": "private"},
        {"private": False, "visibility": "internal"},
        {"private": False, "visibility": "private"},
        {"visibility": "public"},
        {},
    ],
)
def test_inspection_excludes_nonpublic_sources_before_recording_content(inspect_source, repository):
    row, calls, args = inspect_source(repository)
    assert row["disposition"] == "excluded" and row["reason"] == "non_public_repository"
    assert row["source_access"] == "nonpublic" and "problem_statement" not in row
    assert not calls
    folder = args.out / "owner__repo/1"
    assert not (folder / "source.json").exists() and not (folder / "change.diff").exists()


@pytest.mark.parametrize(
    "repository", [{"private": False, "visibility": "public"}, {"private": False}]
)
def test_inspection_accepts_explicit_public_sources_with_optional_visibility(
    inspect_source, repository
):
    row, calls, args = inspect_source(repository)
    assert row["disposition"] == "eligible" and row["source_access"] == "public"
    assert row["problem_statement"] == "Fix normalization\n\nOriginal report"
    assert (
        any(argv[0] == "gh" for argv in calls) and (args.out / "owner__repo/1/source.json").exists()
    )


def test_cached_eligible_inspection_cannot_bypass_public_source_check(tmp_path, monkeypatch):
    folder = tmp_path / "inspection/owner__repo/1"
    folder.mkdir(parents=True)
    source = folder / "source.json"
    ex.dump(source, dict(base=dict(repo=dict(private=True, visibility="private"))))
    ex.dump(folder / "record.json", dict(disposition="eligible", source_snapshot=str(source)))
    discovery = tmp_path / "discovery.json"
    ex.dump(discovery, dict(candidates=[dict(repo="owner/repo", number=1)]))
    args = SimpleNamespace(
        discovery=discovery,
        comparison_corpus=None,
        sources=tmp_path / "sources",
        out=tmp_path / "inspection",
    )
    monkeypatch.setattr(ex, "gh_json", lambda *a: pytest.fail("Cached inspection must not fetch"))
    with pytest.raises(ex.NonPublicRepository):
        ex.inspect_discovery(args)
    assert not (args.out / "catalog.json").exists()


def test_mining_rechecks_old_catalogue_source_visibility(tmp_path):
    source = tmp_path / "source.json"
    ex.dump(source, dict(base=dict(repo=dict(private=True))))
    catalog = tmp_path / "catalog.json"
    ex.dump(
        catalog,
        dict(
            candidates=[
                dict(
                    repo="owner/repo", number=1, disposition="eligible", source_snapshot=str(source)
                )
            ]
        ),
    )
    image = tmp_path / "image.json"
    ex.dump(image, dict(collection_exit=0, repo="owner/repo"))
    args = SimpleNamespace(
        catalog=catalog, image=image, previous=[], limit=1, out=tmp_path / "mining"
    )
    with pytest.raises(ex.NonPublicRepository):
        ex.mine(args)
    assert not (args.out / "run.json").exists()
