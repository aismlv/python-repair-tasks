"""Preserve original source wording and create reproducible wording pairs."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tomllib
from pathlib import Path

from workflow import command, dump, index, sha


def source_text(snapshot):
    if "title" in snapshot and "body" in snapshot:
        return snapshot["title"] + "\n\n" + (snapshot["body"] or ""), "pr_title_body"
    if "commit" in snapshot and "message" in snapshot["commit"]:
        return snapshot["commit"]["message"], "commit_message"
    raise ValueError("Snapshot lacks an original PR body or commit message")


def unchanged_assets(path):
    return {
        str(p.relative_to(path)): sha(p)
        for p in path.rglob("*")
        if p.is_file() and str(p.relative_to(path)) not in ("task.toml", "instruction.md")
    }


def materialize(runs, out, metadata_dir=None):
    import tomli_w

    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    sources = out / "sources"
    sources.mkdir()
    records = []
    try:
        for run in runs:
            for source in sorted((Path(run) / "tasks").iterdir()):
                if not (source / "task.toml").is_file():
                    continue
                config = tomllib.loads((source / "task.toml").read_text())
                meta = config["metadata"]["repo2env"]
                reference = meta.get("reference")
                if not reference:
                    raise ValueError(f"No source reference: {source}")
                # Optional associated-PR snapshot is explicit, evaluator-side provenance.
                supplied = (
                    Path(metadata_dir) / (source.name + ".associated-pr.json")
                    if metadata_dir
                    else None
                )
                if supplied is None or not supplied.exists():
                    supplied = (
                        Path(metadata_dir) / (source.name + ".json") if metadata_dir else None
                    )
                if supplied and supplied.is_file():
                    snapshot_bytes = supplied.read_bytes()
                else:
                    kind = "pulls" if "/pull/" in reference else "commits"
                    endpoint = f"repos/{meta['repo']}/{kind}/{reference.rsplit('/', 1)[1]}"
                    snapshot_bytes = command(["gh", "api", endpoint], timeout=60).stdout.encode()
                snapshot = json.loads(snapshot_bytes)
                text, mode = source_text(snapshot)
                if not text.strip():
                    raise ValueError("Empty source report")
                target = out / "tasks" / (source.name + "-original")
                if target.exists():
                    raise ValueError(f"Duplicate source task: {source.name}")
                shutil.copytree(source, target)
                source_file = sources / (source.name + ".json")
                source_file.write_bytes(snapshot_bytes)
                (target / "instruction.md").write_bytes(text.encode())
                config["task"]["name"] += "-original"
                config["task"]["description"] = snapshot.get("title", text.splitlines()[0])
                config["metadata"]["category"] = "software_change"
                config["metadata"]["original_source"] = dict(
                    mode=mode,
                    reference=snapshot.get("html_url", reference),
                    snapshot_sha256=sha(source_file),
                    instruction_sha256=sha(target / "instruction.md"),
                    generated_task=source.name,
                    generated_task_toml_sha256=sha(source / "task.toml"),
                    transformation="none: exact title + two LF characters + original body, or exact commit message",
                )
                config["metadata"]["repo2env"]["content_hash"] = (
                    "sha256:"
                    + hashlib.sha256(
                        text.encode() + b"\0" + (target / "solution/patch.diff").read_bytes()
                    ).hexdigest()
                )
                (target / "task.toml").write_bytes(tomli_w.dumps(config).encode())
                if unchanged_assets(source) != unchanged_assets(target):
                    raise ValueError("Non-prompt assets changed")
                records.append(
                    dict(
                        instance_id=target.name,
                        generated_task=source.name,
                        repo=meta["repo"],
                        base_commit=meta["ref"],
                        mode=mode,
                        reference=snapshot.get("html_url", reference),
                        snapshot=str(source_file),
                        snapshot_sha256=sha(source_file),
                        instruction_sha256=sha(target / "instruction.md"),
                    )
                )
        dump(out / "source-map.json", dict(tasks=records, no_llm_calls=True))
        return records
    finally:
        index(out)


def pair(original_run, curated_run, out):
    records = json.loads((original_run / "source-map.json").read_text())["tasks"]
    lookup = {r["generated_task"]: r for r in records}
    pairs = []
    for edited in sorted((curated_run / "tasks").iterdir()):
        key = edited.name.removesuffix("-reviewed")
        if key not in lookup:
            continue
        row = lookup[key]
        original = original_run / "tasks" / row["instance_id"]
        a = tomllib.loads((original / "task.toml").read_text())["metadata"]["repo2env"]
        b = tomllib.loads((edited / "task.toml").read_text())["metadata"]["repo2env"]
        if a["ref"] != b["ref"] or unchanged_assets(original) != unchanged_assets(edited):
            raise ValueError("Wording pair has different base/fix/test/environment assets")
        pairs.append(
            dict(
                original=row["instance_id"],
                rewritten=edited.name,
                repo=row["repo"],
                base_commit=row["base_commit"],
                assets=unchanged_assets(original),
                original_instruction_sha256=sha(original / "instruction.md"),
                rewritten_instruction_sha256=sha(edited / "instruction.md"),
            )
        )
    dump(
        out,
        dict(
            pairs=pairs,
            agent_runs=0,
            interpretation="Prepared same-base wording pairs; no difficulty or solve-rate effect measured.",
        ),
    )


def environment_variant(task, image_file, previous_image, out):
    """Record an additive system-dependency condition without editing source/tests/text."""
    import tomli_w

    new = json.loads(image_file.read_text())
    old = json.loads(previous_image.read_text())
    if new["repo"] != old["repo"] or new["ref"] != old["ref"]:
        raise ValueError("Bootstrap repository/ref changed")
    if (image_file.parent / "installed.txt").read_bytes() != (
        previous_image.parent / "installed.txt"
    ).read_bytes():
        raise ValueError("Python environment changed")
    inventories = []
    for image in (old, new):
        output = command(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                image["image_tag"],
                "dpkg-query",
                "-W",
                "-f=${binary:Package}=${Version}\n",
            ]
        ).stdout
        inventories.append(dict(line.split("=", 1) for line in output.splitlines()))
    if any(inventories[1].get(k) != v for k, v in inventories[0].items()):
        raise ValueError("Existing system package version changed")
    additions = {k: v for k, v in inventories[1].items() if k not in inventories[0]}
    out.mkdir(parents=True, exist_ok=False)
    target = out / "tasks" / (task.name + "-env")
    shutil.copytree(task, target)
    config = tomllib.loads((target / "task.toml").read_text())
    dockerfile = target / "environment/Dockerfile"
    content = dockerfile.read_text()
    expected = "FROM " + old["image_tag"] + "\n"
    if expected not in content:
        raise ValueError("Unexpected original bootstrap image")
    dockerfile.write_text(content.replace(expected, "FROM " + new["image_tag"] + "\n", 1))
    config["task"]["name"] += "-env"
    meta = config["metadata"]["repo2env"]
    meta[meta["pipeline"]]["bootstrap_image"] = new["image_digest"]
    meta["reproducibility"]["image_ref"] = new["image_tag"]
    meta["reproducibility"]["image_tag"] = new["image_tag"]
    config["metadata"]["local_environment"] = dict(
        condition="additive system dependencies",
        additions=additions,
        previous_image=old["image_digest"],
        image=new["image_digest"],
        existing_python_versions_unchanged=True,
        existing_system_versions_unchanged=True,
    )
    (target / "task.toml").write_bytes(tomli_w.dumps(config).encode())
    before = unchanged_assets(task)
    after = unchanged_assets(target)
    before.pop("environment/Dockerfile")
    after.pop("environment/Dockerfile")
    if (
        before != after
        or (task / "instruction.md").read_bytes() != (target / "instruction.md").read_bytes()
    ):
        raise ValueError("Task source/tests or original text changed")
    sources = out / "sources"
    sources.mkdir()
    original = config["metadata"]["original_source"]["generated_task"]
    snapshot = task.parent.parent / "sources" / (original + ".json")
    shutil.copy2(snapshot, sources / snapshot.name)
    dump(out / "environment.json", config["metadata"]["local_environment"])
    index(out)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    m = sub.add_parser("materialize")
    m.add_argument("--runs", type=Path, nargs="+", required=True)
    m.add_argument("--metadata-dir", type=Path)
    m.add_argument("--out", type=Path, required=True)
    pa = sub.add_parser("pair")
    pa.add_argument("--original", type=Path, required=True)
    pa.add_argument("--curated", type=Path, required=True)
    pa.add_argument("--out", type=Path, required=True)
    en = sub.add_parser("environment-variant")
    en.add_argument("--task", type=Path, required=True)
    en.add_argument("--image", type=Path, required=True)
    en.add_argument("--previous-image", type=Path, required=True)
    en.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if args.action == "materialize":
        print(
            f"Preserved {len(materialize(args.runs, args.out, args.metadata_dir))} original source reports"
        )
    elif args.action == "pair":
        pair(args.original, args.curated, args.out)
    else:
        environment_variant(args.task, args.image, args.previous_image, args.out)
