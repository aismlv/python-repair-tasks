import hashlib
import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import huggingface_hub
import pytest
from huggingface_hub.errors import RepositoryNotFoundError

import hub_dataset as hd
from workflow import dump, sha


def make_release(folder, *, extra_member=False, text=b"fixture"):
    folder.mkdir(exist_ok=True)
    (folder / "data").mkdir(exist_ok=True)
    (folder / "data/tasks.jsonl").write_bytes(b"{}\n")
    (folder / "README.md").write_bytes(text)
    members = {"asset.txt": dict(bytes=len(text), sha256=hashlib.sha256(text).hexdigest())}
    contents = {
        "asset.txt": text,
        "task-index.jsonl": b"{}\n",
        "release-member-hashes.json": json.dumps(members).encode(),
    }
    if extra_member:
        contents["debug.jsonl"] = b"not in manifest"
    with tarfile.open(folder / "task-assets.tar.gz", "w:gz") as archive:
        for name, data in contents.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    dump(
        folder / "manifest.json",
        dict(tasks=1, members=members, archive_sha256=sha(folder / "task-assets.tar.gz")),
    )
    dump(
        folder / "checksums.json",
        {
            str(p.relative_to(folder)): sha(p)
            for p in folder.rglob("*")
            if p.is_file() and p.name != "checksums.json"
        },
    )


@pytest.fixture
def publication(tmp_path, monkeypatch):
    folder = tmp_path / "release"
    make_release(folder)
    remote = dict(head=None, private=False, snapshots={})
    calls = []

    class API:
        def repo_info(self, **kw):
            if remote["head"] is None:
                request = httpx.Request("GET", "https://example.invalid")
                raise RepositoryNotFoundError(
                    "not created", response=httpx.Response(404, request=request)
                )
            if remote.pop("fail_next_info", False):
                raise ConnectionError("info interrupted")
            return SimpleNamespace(
                sha=kw.get("revision", remote["head"]), private=remote["private"]
            )

        def create_repo(self, **kw):
            assert kw["exist_ok"] is False and remote["head"] is None
            remote.update(
                head="initial",
                private=kw["private"],
                fail_next_info=remote.get("fail_after_create", False),
            )
            remote["snapshots"]["initial"] = {".gitattributes": b"fixture"}
            calls.append("create")
            if remote.get("lost_create"):
                raise ConnectionError("create response lost")
            return "https://huggingface.co/datasets/owner/tasks"

        def list_repo_files(self, **kw):
            return list(remote["snapshots"][kw["revision"]])

        def upload_folder(self, **kw):
            calls.append("upload")
            assert kw["parent_commit"] == remote["head"] == "initial"
            root = Path(kw["folder_path"])
            expected = set(json.loads((root / "checksums.json").read_text())) | {"checksums.json"}
            assert set(kw["allow_patterns"]) == expected
            if remote.get("fail_upload"):
                raise ConnectionError("upload failed")
            files = {name: (root / name).read_bytes() for name in kw["allow_patterns"]}
            remote["snapshots"]["release"] = dict(remote["snapshots"]["initial"], **files)
            if remote.get("extra_remote"):
                remote["snapshots"]["release"]["data/other.jsonl"] = b"unlisted"
            remote["head"] = "release"
            if remote.get("lost_response"):
                raise ConnectionError("upload response lost")
            return SimpleNamespace(oid="release")

    def download(repo, filename, *, repo_type, revision):
        assert repo == "owner/tasks" and repo_type == "dataset"
        if remote.get("fail_download"):
            raise ConnectionError("download interrupted")
        path = tmp_path / "downloads" / revision / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(remote["snapshots"][revision][filename])
        return str(path)

    monkeypatch.setattr(huggingface_hub, "HfApi", API)
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", download)
    return folder, remote, calls


@pytest.mark.parametrize("private", [False, True])
def test_resume_verifies_recorded_commit_without_reupload(publication, private):
    folder, remote, calls = publication
    flags = dict(public=not private, private=private)
    remote["fail_download"] = True
    with pytest.raises(ConnectionError, match="download interrupted"):
        hd.publish(folder, "owner/tasks", **flags)
    with pytest.raises(ValueError, match="explicit --resume"):
        hd.publish(folder, "owner/tasks", **flags)
    remote["fail_download"] = False
    result = hd.publish(folder, "owner/tasks", resume=True, **flags)
    assert (
        result["revision"] == "release"
        and result["remote_inventory_verified"]
        and result["download_verified"]
    )
    assert result["private"] is remote["private"] is private and result["public"] is (not private)
    assert json.loads((folder.parent / "release-hub-receipt.json").read_text()) == result
    assert calls == ["create", "upload"]


def test_resume_retries_upload_only_on_recorded_initial_head(publication):
    folder, remote, calls = publication
    remote["fail_upload"] = True
    with pytest.raises(ConnectionError):
        hd.publish(folder, "owner/tasks", private=True)
    remote["fail_upload"] = False
    assert hd.publish(folder, "owner/tasks", private=True, resume=True)["revision"] == "release"
    assert calls == ["create", "upload", "upload"]


def test_lost_upload_response_verifies_existing_commit(publication):
    folder, remote, calls = publication
    remote["lost_response"] = True
    with pytest.raises(ConnectionError):
        hd.publish(folder, "owner/tasks", private=True)
    assert hd.publish(folder, "owner/tasks", private=True, resume=True)["download_verified"]
    assert calls == ["create", "upload"]


def test_unrelated_head_is_neither_overwritten_nor_saved_as_release(publication):
    folder, remote, calls = publication
    remote["fail_upload"] = True
    with pytest.raises(ConnectionError):
        hd.publish(folder, "owner/tasks", public=True)
    remote["head"] = "unrelated"
    remote["snapshots"]["unrelated"] = {"other.txt": b"unrelated"}
    with pytest.raises(ValueError, match="Remote file inventory"):
        hd.publish(folder, "owner/tasks", public=True, resume=True)
    state = json.loads((folder.parent / "release-hub-pending.json").read_text())
    assert "revision" not in state and calls == ["create", "upload"]


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("recorded_revision", [False, True])
def test_resume_refuses_changed_visibility(publication, private, recorded_revision):
    folder, remote, calls = publication
    flags = dict(public=not private, private=private)
    remote["fail_upload"] = not recorded_revision
    if recorded_revision:
        hd.publish(folder, "owner/tasks", **flags)
    else:
        with pytest.raises(ConnectionError):
            hd.publish(folder, "owner/tasks", **flags)
    remote["private"] = not private
    with pytest.raises(ValueError, match="visibility will not be changed"):
        hd.publish(folder, "owner/tasks", resume=True, **flags)
    assert calls == ["create", "upload"] and remote["private"] is (not private)


def test_resume_refuses_changed_local_release_or_requested_visibility(publication):
    folder, remote, calls = publication
    hd.publish(folder, "owner/tasks", public=True)
    with pytest.raises(ValueError, match="another release or visibility"):
        hd.publish(folder, "owner/tasks", private=True, resume=True)
    make_release(folder, text=b"changed")
    with pytest.raises(ValueError, match="another release"):
        hd.publish(folder, "owner/tasks", public=True, resume=True)
    assert calls == ["create", "upload"]


@pytest.mark.parametrize("unexpected", ["local-jsonl", "archive-member"])
def test_unlisted_contents_rejected_before_hub_creation(publication, unexpected):
    folder, remote, calls = publication
    if unexpected == "local-jsonl":
        (folder / "data/debug.jsonl").write_text("{}\n")
    else:
        make_release(folder, extra_member=True)
    with pytest.raises(ValueError, match="inventory differs|unlisted archive member"):
        hd.publish(folder, "owner/tasks", private=True)
    assert not calls and not (folder.parent / "release-hub-pending.json").exists()


def test_remote_extra_file_blocks_verification_receipt(publication):
    folder, remote, calls = publication
    remote["extra_remote"] = True
    with pytest.raises(ValueError, match="Remote file inventory"):
        hd.publish(folder, "owner/tasks", private=True)
    assert not (folder.parent / "release-hub-receipt.json").exists()
    assert (
        json.loads((folder.parent / "release-hub-pending.json").read_text())["state"] == "uploaded"
    )


def test_ambiguous_create_response_does_not_adopt_existing_repo(publication):
    folder, remote, calls = publication
    remote["lost_create"] = True
    with pytest.raises(ConnectionError, match="create response lost"):
        hd.publish(folder, "owner/tasks", private=True)
    assert (
        json.loads((folder.parent / "release-hub-pending.json").read_text())["state"] == "creating"
    )
    with pytest.raises(ValueError, match="no bound creation receipt"):
        hd.publish(folder, "owner/tasks", private=True, resume=True)
    assert remote["private"] and calls == ["create"]


def test_preexisting_empty_private_namesake_is_not_adopted(publication):
    folder, remote, calls = publication
    remote.update(head="existing", private=True, snapshots={"existing": {".gitattributes": b""}})
    with pytest.raises(ValueError, match="no bound creation receipt"):
        hd.publish(folder, "owner/tasks", private=True)
    assert not calls


@pytest.mark.parametrize("changed_after_creation", [False, True])
def test_resuming_after_create_info_failure_requires_empty_initial_repo(
    publication, changed_after_creation
):
    folder, remote, calls = publication
    remote["fail_after_create"] = True
    with pytest.raises(ConnectionError, match="info interrupted"):
        hd.publish(folder, "owner/tasks", private=True)
    state = json.loads((folder.parent / "release-hub-pending.json").read_text())
    assert state["state"] == "created_unbound" and state["created_url"].endswith("/owner/tasks")
    if changed_after_creation:
        remote["head"] = "unrelated"
        remote["snapshots"]["unrelated"] = {"added.txt": b"new data"}
        with pytest.raises(ValueError, match="changed before initial revision"):
            hd.publish(folder, "owner/tasks", private=True, resume=True)
        assert calls == ["create"]
    else:
        result = hd.publish(folder, "owner/tasks", private=True, resume=True)
        assert result["private"] and result["download_verified"] and calls == ["create", "upload"]
