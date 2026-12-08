"""Portable recipe recovery must never depend on original machine paths."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/repair_tasks"))
from recovery import Bundle


def bundle_fixture(tmp_path, cycle=False):
    root = tmp_path / "downloaded"
    records = {}
    for name, digest, text in [
        (
            "base",
            "a" * 64,
            "FROM local/addon:child\n"
            if cycle
            else "FROM python:3.12-slim@sha256:"
            + "f" * 64
            + "\nCOPY dependencies.lock /opt/dependencies.lock\n",
        ),
        ("addon", "b" * 64, "FROM local/base:root\nCOPY helper.py /opt/helper.py\n"),
    ]:
        tag = "local/base:root" if name == "base" else "local/addon:child"
        metadata = dict(
            repo="owner/repo",
            ref="c" * 40,
            image_tag=tag,
            image_digest="sha256:" + digest,
            platform="linux/arm64",
            dockerfile_sha256=hashlib.sha256(text.encode()).hexdigest(),
        )
        if name == "addon":
            metadata["condition"] = {
                "parent_metadata": "/unavailable-original-machine/base/image.json"
            }
        folder = root / "provenance/environments" / digest
        folder.mkdir(parents=True)
        files = {}
        for label, original, data in [
            ("meta", f"/unavailable-original-machine/{name}/image.json", json.dumps(metadata)),
            ("recipe", f"/unavailable-original-machine/{name}/context/Dockerfile", text),
            (
                "lock",
                f"/unavailable-original-machine/{name}/context/dependencies.lock",
                "pytest==9.0.2\n",
            ),
        ]:
            path = folder / label
            path.write_text(data)
            files[label] = dict(path=original, sha256=hashlib.sha256(data.encode()).hexdigest())
        records[tag] = dict(image_digest="sha256:" + digest, files=files)
    (root / "provenance/environments.json").write_text(json.dumps(dict(images=records)))
    return root


def test_parent_plan_and_context_use_only_portable_copies(tmp_path):
    bundle = Bundle(bundle_fixture(tmp_path))
    plan = bundle.plan("local/addon:child")
    assert [r["metadata"]["image_digest"] for r in plan] == [
        "sha256:" + "a" * 64,
        "sha256:" + "b" * 64,
    ]
    context = bundle.context(plan[0], tmp_path / "context")
    assert (context / "dependencies.lock").read_text() == "pytest==9.0.2\n"
    assert (context / "Dockerfile").read_text().startswith("FROM python:3.12-slim@sha256:")
    assert not Path("/unavailable-original-machine").exists()


def test_recovery_refuses_tampered_recipe_inputs(tmp_path):
    root = bundle_fixture(tmp_path)
    (root / "provenance/environments" / ("a" * 64) / "recipe").write_text("FROM unrelated:image\n")
    with pytest.raises(ValueError, match="hash/path differs"):
        Bundle(root)


def test_recovery_rejects_parent_cycles_before_building(tmp_path):
    bundle = Bundle(bundle_fixture(tmp_path, cycle=True))
    with pytest.raises(ValueError, match="Cyclic"):
        bundle.plan("local/addon:child")


def test_recovery_rejects_portable_path_traversal(tmp_path):
    root = bundle_fixture(tmp_path)
    p = root / "provenance/environments.json"
    data = json.loads(p.read_text())
    record = data["images"]["local/base:root"]
    record["files"]["../../outside"] = record["files"].pop("lock")
    p.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Unsafe portable"):
        Bundle(root)
