"""Rebuild mined-task images from a compact repair-task bundle on this host.

Builds each shared bootstrap recipe once (no cache, pinned public sources), then a
thin offline task image per task with only the task Dockerfile parent changed.
Writes image-map.json (original -> rebuilt image IDs, failures with reasons) for
local evaluation and outside-checkout source-copy auditing. New image IDs are not the frozen tested images; grading on
them is a rebuilt-environment condition. No LLM, no GPU.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

FROM = re.compile(r"(?m)^FROM\s+(\S+)")


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dump(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str) + "\n")
    tmp.replace(path)


def run(args, log, cwd=None, timeout=1800, check=True):
    try:
        r = subprocess.run(
            [str(a) for a in args], cwd=cwd, capture_output=True, text=True, timeout=timeout
        )
        text, code = r.stdout + "\nSTDERR:\n" + r.stderr, r.returncode
    except subprocess.TimeoutExpired as exc:
        text, code = f"Timeout after {timeout}s\n{exc.stdout or ''}\n{exc.stderr or ''}", 124
    with Path(log).open("a") as stream:
        stream.write(f"$ {' '.join(map(str, args))}\n{text}\n[exit {code}]\n")
    if check and code:
        tail = text.strip().splitlines()[-3:]
        raise RuntimeError(
            f"{Path(args[0]).name} {args[1] if len(args) > 1 else ''} failed ({code}): {' | '.join(tail)[:400]}"
        )
    return text, code


class Rebuilder:
    def __init__(self, bundle, out, platform_check=True, target_platform=None):
        self.bundle_root = Path(bundle).resolve()
        from recovery import Bundle  # current checked replication implementation

        self.bundle = Bundle(self.bundle_root)
        self.out = Path(out).resolve()
        self.rows = {
            json.loads(line)["instance_id"]: json.loads(line)
            for line in (self.bundle_root / "task-index.jsonl").read_text().splitlines()
        }
        self.locks, self.lock = {}, threading.Lock()
        self.env_dir = self.out / "environments"
        self.target_platform = target_platform
        self.run_id = hashlib.sha256(str(self.out).encode()).hexdigest()[:10]

    def task_tag(self, row):
        text = (self.bundle_root / row["task_dir"] / "environment/Dockerfile").read_text()
        return FROM.search(text)[1]

    def recipe_lock(self, digest):
        with self.lock:
            return self.locks.setdefault(digest, threading.Lock())

    def build_recipe(self, recipe, built, base_commits):
        """Build one bootstrap layer once; cached by original digest across runs."""
        meta = recipe["metadata"]
        digest = meta["image_digest"]
        folder = self.env_dir / digest[7:19]
        with self.recipe_lock(digest):
            done = folder / "image.json"
            if done.exists():
                record = json.loads(done.read_text())
                if record.get("status") == "built":
                    expected = self.target_platform or meta["platform"]
                    actual = (
                        run(
                            ["docker", "image", "inspect", "--format", "{{.Id}}", record["tag"]],
                            folder / "resume.log",
                        )[0]
                        .split("\nSTDERR")[0]
                        .strip()
                    )
                    if record.get("platform") != expected or actual != record["image_id"]:
                        raise ValueError("Cached bootstrap platform/image changed")
                    return record
                raise RuntimeError(
                    f"Bootstrap {digest[7:19]} failed earlier: {record.get('error')}"
                )
            if folder.exists():
                folder.rename(
                    folder.with_name(folder.name + "-interrupted-" + uuid.uuid4().hex[:8])
                )
            folder.mkdir(parents=True)
            log = folder / "build.log"
            try:
                context = self.bundle.context(recipe, folder / "context")
                text = (context / "Dockerfile").read_text()
                for parent_tag, parent_digest in recipe["parents"].items():
                    text = re.sub(
                        r"(?m)^FROM " + re.escape(parent_tag) + r"(?=\s|$)",
                        "FROM " + built[parent_digest]["tag"],
                        text,
                    )
                (context / "Dockerfile").write_text(text)
                fetched = []
                if re.search(r"(?m)^COPY\s+repo(?:\s|/)", text):
                    repo, ref = meta["repo"], meta["ref"]
                    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(
                        r"[0-9a-f]{40}", ref
                    ):
                        raise ValueError("Invalid frozen source identity")
                    run(
                        [
                            "git",
                            "clone",
                            "--no-single-branch",
                            f"https://github.com/{repo}.git",
                            context / "repo",
                        ],
                        log,
                        timeout=1800,
                    )
                    for commit in [ref] + sorted(base_commits.get(repo.lower(), ())):
                        _, missing = run(
                            ["git", "cat-file", "-e", commit + "^{commit}"],
                            log,
                            cwd=context / "repo",
                            check=False,
                        )
                        if missing:
                            run(
                                ["git", "fetch", "origin", commit],
                                log,
                                cwd=context / "repo",
                                timeout=300,
                                check=False,
                            )
                            fetched.append(commit)
                    run(["git", "checkout", "--detach", ref], log, cwd=context / "repo")
                    if meta.get("submodules"):
                        run(
                            ["git", "submodule", "update", "--init", "--recursive"],
                            log,
                            cwd=context / "repo",
                            timeout=900,
                        )
                tag = "local/repair-rebuilt:" + self.run_id + "-" + digest[7:19]
                run(
                    [
                        "docker",
                        "build",
                        "--no-cache",
                        "--platform",
                        self.target_platform or meta["platform"],
                        "-t",
                        tag,
                        context,
                    ],
                    log,
                    timeout=3600,
                )
                image_id = (
                    run(["docker", "image", "inspect", "--format", "{{.Id}}", tag], log)[0]
                    .split("\nSTDERR")[0]
                    .strip()
                )
                installed, code = run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--network",
                        "none",
                        "--memory",
                        "3g",
                        "--cpus",
                        "4",
                        tag,
                        "uv",
                        "pip",
                        "freeze",
                        "--python",
                        "/opt/task-venv/bin/python",
                    ],
                    log,
                    check=False,
                )
                installed = installed.split("\nSTDERR:")[0]
                (folder / "installed.txt").write_text(installed)
                original = self.bundle.files.get(
                    str(Path(recipe["original"]).parent / "installed.txt")
                )
                same = (
                    (original.read_text().splitlines() == installed.splitlines())
                    if original and not code
                    else None
                )
                shutil.rmtree(context / "repo", ignore_errors=True)  # keep logs, not full clones
                record = dict(
                    status="built",
                    tag=tag,
                    image_id=image_id,
                    original_image_id=digest,
                    repo=meta["repo"],
                    ref=meta["ref"],
                    platform=self.target_platform or meta["platform"],
                    original_platform=meta["platform"],
                    installed_versions_match=same,
                    fetched_commits=fetched,
                    finished_utc=now(),
                )
            except Exception as exc:
                shutil.rmtree(folder / "context" / "repo", ignore_errors=True)
                record = dict(
                    status="failed",
                    original_image_id=digest,
                    repo=meta.get("repo"),
                    error=f"{type(exc).__name__}: {exc}",
                    finished_utc=now(),
                )
            dump(done, record)
            if record["status"] != "built":
                raise RuntimeError(f"Bootstrap {digest[7:19]} failed: {record['error']}")
            return record

    def build_environment(self, tag, base_commits):
        built = {}
        plan = self.bundle.plan(tag)
        for recipe in plan:
            built[recipe["metadata"]["image_digest"]] = self.build_recipe(
                recipe, built, base_commits
            )
        leaf = built[self.bundle.recipe(tag)["metadata"]["image_digest"]]
        return dict(
            leaf,
            layers=len(plan),
            chain_versions_match=[
                built[r["metadata"]["image_digest"]]["installed_versions_match"] for r in plan
            ],
        )

    def build_task(self, task_id, environment):
        row = self.rows[task_id]
        folder = self.out / "tasks" / task_id
        done = folder / "image.json"
        if done.exists():
            record = json.loads(done.read_text())
            if record.get("status") == "built":
                actual = (
                    run(
                        [
                            "docker",
                            "image",
                            "inspect",
                            "--format",
                            "{{.Id}}",
                            record["rebuilt_tag"],
                        ],
                        folder / "resume.log",
                    )[0]
                    .split("\nSTDERR")[0]
                    .strip()
                )
                if actual != record["rebuilt_image_id"]:
                    raise ValueError("Cached task image changed")
            return record
        if folder.exists():
            folder.rename(folder.with_name(folder.name + "-interrupted-" + uuid.uuid4().hex[:8]))
        folder.mkdir(parents=True)
        record = dict(
            instance_id=task_id,
            original_image_id=row["image_id"],
            environment_tag=environment["source_tag"],
        )
        try:
            if environment.get("status") != "built":
                raise RuntimeError(
                    "Environment rebuild failed: " + environment.get("error", "unknown")
                )
            source = self.bundle_root / row["task_dir"] / "environment"
            context = folder / "environment"
            shutil.copytree(source, context)
            original = (source / "Dockerfile").read_text()
            (context / "Dockerfile").write_text(
                FROM.sub(
                    lambda m: (
                        "FROM " + environment["tag"] if m[1] == environment["source_tag"] else m[0]
                    ),
                    original,
                    count=1,
                )
            )
            tag = "local/repair-rebuilt-task:" + self.run_id + "-" + task_id.lower()[:110]
            log = folder / "build.log"
            run(
                [
                    "docker",
                    "build",
                    "--no-cache",
                    "--network",
                    "none",
                    "--platform",
                    environment["platform"],
                    "-t",
                    tag,
                    context,
                ],
                log,
                timeout=1200,
            )
            image_id = (
                run(["docker", "image", "inspect", "--format", "{{.Id}}", tag], log)[0]
                .split("\nSTDERR")[0]
                .strip()
            )
            head, _ = run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "-w",
                    "/workspace",
                    tag,
                    "bash",
                    "-c",
                    "git rev-parse HEAD; git status --porcelain | head -5",
                ],
                log,
                check=False,
            )
            lines = head.split("\nSTDERR:")[0].strip().splitlines()
            if not lines or lines[0] != row["base_commit"]:
                raise RuntimeError(
                    f"Rebuilt workspace HEAD {lines[:1]} differs from base {row['base_commit']}"
                )
            record.update(
                status="built",
                rebuilt_tag=tag,
                rebuilt_image_id=image_id,
                environment_image_id=environment["image_id"],
                environment_versions_match=environment["installed_versions_match"],
                dirty_workspace=bool(lines[1:]),
            )
        except Exception as exc:
            record.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        record["finished_utc"] = now()
        dump(done, record)
        return record


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--task", action="append", help="Restrict to these task IDs (repeatable).")
    p.add_argument("--task-file", type=Path, help="File with one task ID per line.")
    p.add_argument("--env-jobs", type=int, default=3)
    p.add_argument("--task-jobs", type=int, default=6)
    args = p.parse_args()
    r = Rebuilder(args.bundle, args.out)
    chosen = list(args.task or []) + (args.task_file.read_text().split() if args.task_file else [])
    ids = sorted(set(chosen) or r.rows)
    unknown = set(ids) - set(r.rows)
    if unknown:
        raise SystemExit(f"Unknown task IDs: {sorted(unknown)[:5]}")
    r.out.mkdir(parents=True, exist_ok=True)
    if not (r.out / "run.json").exists():
        dump(
            r.out / "run.json",
            dict(
                started_utc=now(),
                bundle=str(r.bundle_root),
                script_sha256=sha(__file__),
                recovery_sha256=sha(Path(__file__).with_name("recovery.py")),
                no_llm=True,
                no_gpu=True,
                condition="No-cache bootstrap builds from portable recipes and pinned public commits; offline task builds "
                "changing only the task Dockerfile parent. New image IDs; tests, patches and flags unchanged.",
            ),
        )
    by_env = {}
    for task_id in ids:
        by_env.setdefault(r.task_tag(r.rows[task_id]), []).append(task_id)
    base_commits = {}
    for task_id in ids:
        row = r.rows[task_id]
        base_commits.setdefault(row["repo"].lower(), set()).add(row["base_commit"])
    print(json.dumps(dict(tasks=len(ids), environments=len(by_env))), flush=True)

    def environment(tag):
        try:
            return dict(r.build_environment(tag, base_commits), source_tag=tag)
        except Exception as exc:
            return dict(status="failed", source_tag=tag, error=f"{type(exc).__name__}: {exc}")

    with ThreadPoolExecutor(args.env_jobs) as pool:
        envs = dict(zip(by_env, pool.map(environment, by_env)))
    for tag, env in envs.items():
        print(
            json.dumps(dict(environment=tag[:80], status=env["status"], error=env.get("error"))),
            flush=True,
        )
    jobs = [(t, envs[tag]) for tag, tasks in by_env.items() for t in tasks]
    records, count = {}, 0
    with ThreadPoolExecutor(args.task_jobs) as pool:
        for record in pool.map(lambda job: r.build_task(*job), jobs):
            records[record["instance_id"]] = record
            count += 1
            if count % 25 == 0 or record["status"] != "built":
                print(
                    json.dumps(
                        dict(
                            done=count,
                            total=len(jobs),
                            task=record["instance_id"],
                            status=record["status"],
                            error=record.get("error"),
                        )
                    ),
                    flush=True,
                )
    existing, known_envs = {}, {}
    if (r.out / "image-map.json").exists():
        previous = json.loads((r.out / "image-map.json").read_text())
        existing, known_envs = previous["tasks"], previous["environments"]
    existing.update(records)
    known_envs.update(envs)
    summary = dict(
        updated_utc=now(),
        bundle=str(r.bundle_root),
        tasks=existing,
        environments=known_envs,
        counts=dict(
            built=sum(v["status"] == "built" for v in existing.values()),
            failed=sum(v["status"] != "built" for v in existing.values()),
        ),
    )
    dump(r.out / "image-map.json", summary)
    print(json.dumps(summary["counts"]), flush=True)


if __name__ == "__main__":
    main()
