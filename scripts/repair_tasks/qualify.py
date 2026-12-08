"""Fresh, resumable native control qualification of a complete portable release."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from hub_dataset import checked_task, verify
from isolation import audit, validate_receipt
from rebuild_images import Rebuilder, dump
from workflow import command, controls, sha


def now():
    return datetime.now(timezone.utc).isoformat()


def binding(root):
    return {
        str(p.relative_to(root)): sha(p)
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def valid_result(path, identity):
    if not path.exists():
        return None
    record = json.loads(path.read_text())
    if record["identity"] != identity:
        raise ValueError("Completed task identity changed")
    for name, digest in record["evidence"].items():
        if sha(path.parent / name) != digest:
            raise ValueError("Completed task evidence changed: " + name)
    return record


def summarize(out, selection):
    records = []
    for arch in selection["platforms"]:
        for row in selection["tasks"]:
            path = out / arch.replace("/", "-") / "tasks" / row["instance_id"] / "result.json"
            if path.exists():
                records.append(json.loads(path.read_text()))
    summary = dict(
        updated_utc=now(),
        expected=len(selection["tasks"]) * len(selection["platforms"]),
        completed=len(records),
        qualified=sum(r["qualified"] for r in records),
        statuses=dict(Counter(r["status"] for r in records)),
        by_platform={
            arch: dict(
                completed=sum(r["platform"] == arch for r in records),
                qualified=sum(r["qualified"] and r["platform"] == arch for r in records),
            )
            for arch in selection["platforms"]
        },
    )
    dump(out / "summary.json", summary)
    (out / "results.jsonl").write_text(
        "".join(
            json.dumps(r) + "\n"
            for r in sorted(records, key=lambda r: (r["platform"], r["task_id"]))
        )
    )
    return summary


def prepare(release, out, platforms, workers):
    release = release.resolve()
    out = out.resolve()
    verification = verify(release)
    if workers < 1 or workers > 2:
        raise ValueError("This host profile supports one or two 3GiB control workers")
    out.mkdir(parents=True, exist_ok=False)
    dump(out / "release-verification.json", verification)
    with tarfile.open(release / "task-assets.tar.gz") as archive:
        archive.extractall(out / "bundle", filter="data")
    bundle = out / "bundle"
    rows = [json.loads(line) for line in (bundle / "task-index.jsonl").read_text().splitlines()]
    rebuilder = Rebuilder(bundle, out / "planning")
    groups = defaultdict(list)
    for row in rows:
        checked_task(bundle, row)
        groups[row["repo"]].append(row)
    # Fixed structural pilot, chosen without any new execution outcome.
    wanted = [
        "lepture/mistune",
        "pypa/packaging",
        "pylint-dev/astroid",
        "sympy/sympy",
        "pytest-dev/pytest",
    ]
    pilot = []
    available = [name for name in wanted if name in groups]
    available.extend(sorted(set(groups) - set(wanted)))
    for name in available[:5]:
        candidates = groups[name]
        candidates = sorted(
            candidates,
            key=lambda row: (
                -len(rebuilder.bundle.plan(rebuilder.task_tag(row))),
                row["instance_id"],
            ),
        )
        pilot.append(candidates[0]["instance_id"])
    snapshot = out / "tooling"
    (snapshot / "scripts/repair_tasks").mkdir(parents=True)
    source = Path(__file__).resolve().parents[2]
    for p in (source / "scripts/repair_tasks").iterdir():
        if p.is_file():
            shutil.copy2(p, snapshot / "scripts/repair_tasks" / p.name)
    shutil.copy2(source / "scripts/image_leak.py", snapshot / "scripts/image_leak.py")
    for name in ["uv.lock", "pyproject.toml", "LICENSE"]:
        shutil.copy2(source / name, snapshot / name)
    selection = dict(
        created_utc=now(),
        release=str(release),
        release_checksums_sha256=sha(release / "checksums.json"),
        platforms=platforms,
        workers=workers,
        tasks=rows,
        pilot=pilot,
        tooling_hashes=binding(snapshot),
        bundle_index_sha256=sha(bundle / "task-index.jsonl"),
        settings=dict(
            arm64_test_timeout=180,
            amd64_test_timeout=600,
            containers="No network or host mounts; 3GiB/4CPU/256PIDs per control; at most two workers",
            source="Fresh no-cache shared recipe builds; only task parent and explicit source-copy cleanup change",
            test_scripts="Frozen scripts unchanged, including their internal timeouts",
            no_llm=True,
            no_gpu=True,
        ),
    )
    dump(out / "selection.json", selection)
    summarize(out, selection)
    return dict(tasks=len(rows), pilot=pilot, platforms=platforms, output=str(out))


def hygienic(image, tag, platform, out, modules=None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from image_leak import removal, scan

    packages, copies = scan(image, modules=modules)
    record = dict(original_image_id=image, packages=packages, copies=copies)
    if copies:
        steps = removal(copies)
        dockerfile = "FROM " + tag + "\nRUN " + " && ".join(steps) + "\n"
        (out / "cleanup.Dockerfile").write_text(dockerfile)
        clean_tag = tag + "-clean"
        result = subprocess.run(
            ["docker", "build", "--platform", platform, "-t", clean_tag, "-"],
            input=dockerfile,
            capture_output=True,
            text=True,
            timeout=900,
        )
        (out / "cleanup.log").write_text(result.stdout + "\n" + result.stderr)
        if result.returncode:
            raise RuntimeError("Source-copy cleanup build failed")
        tag = clean_tag
        image = command(["docker", "image", "inspect", "--format", "{{.Id}}", tag]).stdout.strip()
        packages, left = scan(image, modules=packages)
        record.update(cleanup_steps=steps, remaining_copies=left)
        if left:
            raise RuntimeError("Source copies remain after explicit cleanup")
    record.update(image_id=image, tag=tag, passed=True)
    dump(out / "source-copy-scan.json", record)
    return image, tag


def task_timeouts(bundle, task_id, platform):
    """Use declared qualification limits only for their recorded architecture."""
    limits = dict(
        test_timeout_seconds=180 if platform == "linux/arm64" else 600, isolation_timeout_seconds=60
    )
    path = Path(bundle) / "provenance" / task_id / "qualification.json"
    if path.exists():
        receipt = json.loads(path.read_text())
        if receipt.get("platform") == platform:
            for key in limits:
                value = receipt.get(key)
                if type(value) is not int or value <= 0:
                    raise ValueError("Qualification " + key + " must be a positive integer")
                limits[key] = value
    return limits


def task(rebuilder, row, environment, arch, selection):
    started = time.monotonic()
    key = row["instance_id"]
    out = rebuilder.out / "tasks" / key
    qualification_path = rebuilder.bundle_root / "provenance" / key / "qualification.json"
    identity = dict(
        task_id=key,
        platform=arch,
        source_controls_sha256=row["controls_sha256"],
        selection_sha256=selection["selection_sha256"],
        qualification_sha256=sha(qualification_path) if qualification_path.exists() else None,
    )
    previous = valid_result(out / "result.json", identity)
    if previous:
        return previous
    result = dict(
        identity=identity,
        task_id=key,
        repo=row["repo"],
        platform=arch,
        started_utc=now(),
        qualified=False,
        status="infrastructure_error",
    )
    try:
        _, _, _, old_record = checked_task(rebuilder.bundle_root, row)
        limits = task_timeouts(rebuilder.bundle_root, key, arch)
        result.update(limits)
        old_proof = rebuilder.bundle_root / "provenance" / key
        proof_path = next(
            p
            for p in [
                old_proof / "final-isolation.json",
                old_proof / "controls/source-isolation.json",
            ]
            if p.exists()
        )
        proof_bytes = proof_path.read_bytes()
        if hashlib.sha256(proof_bytes).hexdigest() != old_record["isolation_receipt_sha256"]:
            raise ValueError("Bound source-isolation proof changed before source-copy scanning")
        modules = sorted(json.loads(proof_bytes)["observed"]["imports"])
        image_record = rebuilder.build_task(key, environment)
        attempts = out / "attempts"
        attempts.mkdir(exist_ok=True)
        attempt = attempts / f"{len(list(attempts.iterdir())) + 1:04d}"
        attempt.mkdir()
        dump(attempt / "image.json", image_record)
        if image_record["status"] != "built":
            raise RuntimeError(image_record["error"])
        if image_record["dirty_workspace"]:
            raise ValueError("Rebuilt image contains a dirty checkout")
        native = attempt / "task" / key
        shutil.copytree(rebuilder.bundle_root / row["task_dir"], native)
        (native / "environment/Dockerfile").write_bytes(
            (out / "environment/Dockerfile").read_bytes()
        )
        changed = {
            str(p.relative_to(native))
            for p in native.rglob("*")
            if p.is_file()
            and sha(p) != sha(rebuilder.bundle_root / row["task_dir"] / p.relative_to(native))
        }
        if changed != {"environment/Dockerfile"}:
            raise ValueError("Task assets changed beyond bootstrap parent")
        image, tag = hygienic(
            image_record["rebuilt_image_id"],
            image_record["rebuilt_tag"],
            arch,
            attempt,
            modules=modules,
        )
        cleanup = json.loads((attempt / "source-copy-scan.json").read_text()).get(
            "cleanup_steps", []
        )
        if cleanup:
            with (native / "environment/Dockerfile").open("a") as stream:
                stream.write("\nRUN " + " && ".join(cleanup) + "\n")
        controls(
            SimpleNamespace(
                task=native,
                out=attempt / "controls",
                platform=arch,
                image=tag,
                test_timeout=limits["test_timeout_seconds"],
            )
        )
        control_path = attempt / "controls/controls.json"
        control = json.loads(control_path.read_text())
        result.update(
            functional_controls_qualified=control["qualified"],
            image_id=image,
            dependency_versions_match=all(v is True for v in environment["chain_versions_match"]),
            source_copy_hygiene=True,
            control_counts={
                name: {
                    k: record.get("details", {}).get(k)
                    for k in ("f2p_total", "f2p_passed", "p2p_total", "p2p_passed", "parse_status")
                }
                if record.get("details")
                else dict(error=record.get("error"))
                for name, record in control["results"].items()
            },
        )
        if not control["qualified"]:
            result["status"] = (
                "control_error"
                if any(v.get("error") for v in control["results"].values())
                else "functional_failure"
            )
        else:
            proof = audit(
                dict(
                    instance_id=key,
                    repo=row["repo"],
                    base_commit=row["base_commit"],
                    task_dir=str(native),
                    controls=str(control_path),
                    source_snapshot=str(rebuilder.bundle_root / row["source"]),
                ),
                modules,
                attempt / "source-isolation.json",
                timeout=limits["isolation_timeout_seconds"],
            )
            result["strict_isolation_passed"] = proof["passed"]
            result["status"] = (
                "isolation_failure"
                if not proof["passed"]
                else "dependency_drift"
                if not result["dependency_versions_match"]
                else "qualified"
            )
            if proof["passed"]:
                validate_receipt(
                    native,
                    control_path,
                    rebuilder.bundle_root / row["source"],
                    [attempt / "source-isolation.json"],
                )
            result["qualified"] = result["status"] == "qualified"
    except Exception as error:
        result.update(error=str(error), error_type=type(error).__name__)
    result.update(finished_utc=now(), elapsed_seconds=round(time.monotonic() - started, 2))
    # Bind every preserved task/condition/proof byte before considering resume.
    out.mkdir(parents=True, exist_ok=True)
    result["evidence"] = binding(out)
    dump(out / "result.json", result)
    print(
        json.dumps({k: result[k] for k in ("task_id", "platform", "status", "elapsed_seconds")}),
        flush=True,
    )
    return result


def run(out, phase):
    out = out.resolve()
    lock = (out / "controller.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    selection = json.loads((out / "selection.json").read_text())
    if binding(out / "tooling") != selection["tooling_hashes"]:
        raise ValueError("Frozen tooling changed")
    if sha(out / "bundle/task-index.jsonl") != selection["bundle_index_sha256"]:
        raise ValueError("Frozen bundle index changed")
    selection["selection_sha256"] = sha(out / "selection.json")
    ids = (
        set(selection["pilot"])
        if phase == "pilot"
        else {r["instance_id"] for r in selection["tasks"]}
    )
    for arch in selection["platforms"]:
        rebuilder = Rebuilder(out / "bundle", out / arch.replace("/", "-"), target_platform=arch)
        selected = [row for row in selection["tasks"] if row["instance_id"] in ids]
        base_commits = defaultdict(set)
        for row in selection["tasks"]:
            base_commits[row["repo"].lower()].add(row["base_commit"])
        groups = defaultdict(list)
        for row in selected:
            groups[rebuilder.task_tag(row)].append(row)
        for tag, rows in groups.items():
            try:
                environment = dict(rebuilder.build_environment(tag, base_commits), source_tag=tag)
            except Exception as error:
                environment = dict(status="failed", source_tag=tag, error=str(error))
            with ThreadPoolExecutor(selection["workers"]) as pool:
                for _ in pool.map(
                    lambda row: task(rebuilder, row, environment, arch, selection), rows
                ):
                    summarize(out, selection)
    summary = summarize(out, selection)
    dump(
        out / (phase + "-completed.json"),
        dict(summary, phase_expected=len(ids) * len(selection["platforms"]), finished_utc=now()),
    )
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--platform", action="append", choices=["linux/arm64", "linux/amd64"], required=True
    )
    p.add_argument("--workers", type=int, default=2)
    p = sub.add_parser("run")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--phase", choices=["pilot", "all"], required=True)
    a = parser.parse_args()
    print(
        json.dumps(
            prepare(a.release, a.out, a.platform, a.workers)
            if a.command == "prepare"
            else run(a.out, a.phase)
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
