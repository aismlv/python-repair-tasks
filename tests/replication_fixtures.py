"""Synthetic bound receipts and tiny recipe graphs; never execution evidence."""

import json
import tomllib
from pathlib import Path

from workflow import dump, sha

TASK_IMAGE = "sha256:" + "c" * 64
BOOTSTRAP_IMAGE = "sha256:" + "b" * 64
PARENT_IMAGE = "sha256:" + "a" * 64


def write_isolation_proof(task, control_path, source_path, destination):
    task = Path(task)
    control_path = Path(control_path)
    control = json.loads(control_path.read_text())
    control.setdefault("image_id", TASK_IMAGE)
    dump(control_path, control)
    meta = tomllib.loads((task / "task.toml").read_text())["metadata"]["repo2env"]
    observed = dict(
        passed=True,
        head=meta["ref"],
        refs="refs/heads/base",
        remotes="",
        dirty="",
        fsck=dict(exit_code=0, stdout="", stderr=""),
        future_objects_present=[],
        evaluator_directories_present=[],
        imports={"library": "/workspace/library/__init__.py"},
    )
    proof = dict(
        instance_id=control["task_id"],
        repo=meta["repo"],
        image_id=control["image_id"],
        task_hashes=control["task_hashes"],
        controls_sha256=sha(control_path),
        observed=observed,
        passed=True,
        exit_code=0,
        stderr="",
    )
    dump(destination, proof)
    return proof


def environment_inventory(tmp_path):
    from inventory import inventory

    metadata = []
    for name, tag, digest, parent in [
        ("base", "local/base", PARENT_IMAGE, None),
        ("child", "local/fixture", BOOTSTRAP_IMAGE, "base"),
    ]:
        folder = tmp_path / name
        (folder / "context").mkdir(parents=True)
        text = (
            "FROM python:3.12-slim@sha256:" + "f" * 64 + "\n"
            if parent is None
            else "FROM local/base\n"
        )
        (folder / "context/Dockerfile").write_text(text)
        (folder / "context/dependencies.lock").write_text("pytest==9.0.2\n")
        (folder / "installed.txt").write_text("pytest==9.0.2\n")
        record = dict(
            repo="owner/repo",
            ref="a" * 40,
            image_tag=tag,
            image_digest=digest,
            platform="linux/arm64",
            dockerfile_sha256=sha(folder / "context/Dockerfile"),
        )
        if parent:
            record["condition"] = {
                "parent_metadata": str((tmp_path / parent / "image.json").resolve())
            }
        dump(folder / "image.json", record)
        metadata.append(folder / "image.json")
    out = tmp_path / "environments.json"
    inventory([metadata[-1]], out)
    return out
