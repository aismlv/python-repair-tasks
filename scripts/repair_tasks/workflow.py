"""Local Repo2RLEnv integration. Run from the repository root; see README.md."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import platform
import re
import runpy
import shutil
import subprocess
import tomllib
import urllib.request
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE_REV = "9d8b155766d85f73da6a0c467aec104c821ac49a"
BASE_IMAGE = (
    "python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b"
)


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dump(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, indent=2, default=str) + "\n")


def append(path, value):
    with Path(path).open("a") as f:
        f.write(json.dumps(value, default=str) + "\n")
        f.flush()
        os.fsync(f.fileno())


def command(args, log=None, timeout=900, cwd=None, check=True):
    try:
        r = subprocess.run(
            [str(x) for x in args], text=True, capture_output=True, cwd=cwd, timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        if log:

            def decode(s):
                return s.decode(errors="replace") if isinstance(s, bytes) else (s or "")

            Path(log).write_text(
                decode(exc.stdout) + "\n" + decode(exc.stderr) + f"\nTimeout after {timeout}s\n"
            )
        raise
    if log:
        Path(log).write_text(r.stdout + "\n" + r.stderr)
    if check and r.returncode:
        raise RuntimeError(f"{args[0]} failed ({r.returncode}); see {log}")
    return r


def local_key():
    key = os.environ.get("REPAIR_LLM_API_KEY")
    if not key:
        raise RuntimeError("Set REPAIR_LLM_API_KEY for optional local report synthesis")
    return key


@contextlib.contextmanager
def local_llm(out, model=None):
    """Reuse our flushed wire recorder; never send to a remote model endpoint."""
    from repo2rlenv.spec.input import LLMSpec

    model = model or os.environ.get("REPAIR_LLM_MODEL")
    if not model:
        raise RuntimeError("Set REPAIR_LLM_MODEL for optional report synthesis")
    port = int(os.environ.get("REPAIR_LLM_PORT", "8000"))
    key = local_key()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/models", headers={"Authorization": "Bearer " + key}
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        models = json.load(r)
    if model not in {r["id"] for r in models["data"]}:
        raise RuntimeError(f"Local model {model!r} is not advertised")
    dump(out / "models.json", models)
    proxy_cls = runpy.run_path(
        str(Path(__file__).parent / "trace_proxy.py"),
        init_globals={
            "Path": Path,
            "datetime": datetime,
            "timezone": timezone,
            "os": os,
            "json": json,
        },
    )["TraceProxy"]
    proxy = proxy_cls(out / "llm-wire", upstream_port=port, port=0)
    proxy.start()
    old_key = os.environ.get("REPAIR_LOCAL_KEY")
    os.environ["REPAIR_LOCAL_KEY"] = key
    # Prevent LiteLLM's optional model catalog fetch; no hosted inference/fallback.
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    spec = LLMSpec(
        provider="openai",
        model=model,
        api_key_env="REPAIR_LOCAL_KEY",
        endpoint=f"http://127.0.0.1:{proxy.server.server_port}/v1",
        timeout_sec=240,
        max_concurrent=1,
        fallback=None,
    )
    try:
        yield spec, proxy
    finally:
        proxy.stop()
        if old_key is None:
            os.environ.pop("REPAIR_LOCAL_KEY", None)
        else:
            os.environ["REPAIR_LOCAL_KEY"] = old_key


def index(out):
    dump(
        out / "artifact-index.json",
        {
            str(p.relative_to(out)): sha(p)
            for p in sorted(out.rglob("*"))
            if p.is_file() and p != out / "artifact-index.json" and ".git" not in p.parts
        },
    )


def immutable_image_tag(tag, image_id):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ValueError("Expected a complete Docker image ID")
    return tag + "-" + image_id.removeprefix("sha256:")


def build(args):
    """Build only inside Docker; host checkouts are never imported or installed."""
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    source = args.source.resolve()
    target_platform = getattr(args, "platform", "linux/arm64")
    head = command(["git", "rev-parse", "HEAD"], cwd=source).stdout.strip()
    lock = Path(args.dependencies).resolve()
    # No credentials or unrelated project files enter the build context.
    context = out / "context"
    context.mkdir()
    (context / "dependencies.lock").write_bytes(lock.read_bytes())
    submodules = getattr(args, "submodules", False)
    command(
        [
            "git",
            "clone",
            "--no-hardlinks",
            *(["--recurse-submodules"] if submodules else []),
            str(source),
            str(context / "repo"),
        ],
        out / "clone.log",
    )
    command(
        ["git", "remote", "set-url", "origin", f"https://github.com/{args.repo}.git"],
        cwd=context / "repo",
    )
    pythonpath = "/workspace/src" if (source / "src").exists() else "/workspace"
    system_packages = getattr(args, "system_package", [])
    if any(not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", p) for p in system_packages):
        raise ValueError("Invalid system package name")
    apt_packages = " ".join(["git", "ca-certificates", *system_packages])
    dockerfile = f"""FROM {BASE_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends {
        apt_packages
    } && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv
COPY dependencies.lock /opt/dependencies.lock
RUN uv venv /opt/task-venv && uv pip install --python /opt/task-venv/bin/python --require-hashes -r /opt/dependencies.lock
ENV PATH="/opt/task-venv/bin:$PATH" PYTHONPATH="{pythonpath}" PYTHONDONTWRITEBYTECODE=1
WORKDIR /workspace
COPY repo /workspace
RUN git config --global --add safe.directory /workspace
{
        '''RUN git submodule foreach --recursive 'git checkout -q -B base HEAD && git remote remove origin && git for-each-ref --format="%(refname)" | grep -vx refs/heads/base | xargs -r -n1 git update-ref -d; git reflog expire --expire=now --all; git gc --prune=now'
'''
        if submodules
        else ""
    }\
RUN uv pip install --python /opt/task-venv/bin/python --no-deps --no-build-isolation -e .
"""
    (context / "Dockerfile").write_text(dockerfile)
    tag = f"local/repair-{args.repo.lower().replace('/', '-')}:{head[:12]}-{sha(lock)[:8]}-{sha(context / 'Dockerfile')[:8]}-{target_platform.rsplit('/', 1)[-1]}"
    command(
        ["docker", "build", "--platform", target_platform, "-t", tag, context],
        out / "build.log",
        timeout=1200,
    )
    image = json.loads(command(["docker", "image", "inspect", tag]).stdout)[0]
    immutable_tag = immutable_image_tag(tag, image["Id"])
    command(["docker", "tag", tag, immutable_tag])
    tag = immutable_tag
    smoke = command(
        [
            "docker",
            "run",
            "--rm",
            "--platform",
            target_platform,
            "--network",
            "none",
            "--memory",
            "3g",
            "--cpus",
            "4",
            tag,
            "/opt/task-venv/bin/python",
            "-m",
            "pytest",
            "--collect-only",
            "-q",
        ],
        out / "collection.log",
        timeout=180,
        check=False,
    )
    freeze = command(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            tag,
            "uv",
            "pip",
            "freeze",
            "--python",
            "/opt/task-venv/bin/python",
        ]
    ).stdout
    (out / "installed.txt").write_text(freeze)
    modules = getattr(args, "module", [])
    if any(not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", m) for m in modules):
        raise ValueError("Invalid import module")
    import_probe = None
    if modules:
        script = (
            "import importlib,json; modules="
            + repr(modules)
            + "; "
            + (
                "paths={m:importlib.import_module(m).__file__ for m in modules}; "
                "print(json.dumps(paths)); raise SystemExit(0 if all(p and p.startswith('/workspace/') for p in paths.values()) else 1)"
            )
        )
        probe = command(
            [
                "docker",
                "run",
                "--rm",
                "--platform",
                target_platform,
                "--network",
                "none",
                tag,
                "/opt/task-venv/bin/python",
                "-c",
                script,
            ],
            out / "imports.log",
            check=False,
        )
        import_probe = dict(modules=modules, exit_code=probe.returncode, output=probe.stdout)
    receipt = dict(
        repo=args.repo,
        ref=head,
        image_tag=tag,
        image_digest=image["Id"],
        platform=target_platform,
        collection_exit=smoke.returncode,
        dependencies_sha256=sha(lock),
        dockerfile_sha256=sha(context / "Dockerfile"),
        base_image=BASE_IMAGE,
        test_cmds=["/opt/task-venv/bin/python -m pytest"],
        system_packages=system_packages,
        source_pythonpath=pythonpath,
        import_probe=import_probe,
        submodules=command(
            ["git", "submodule", "status", "--recursive"], cwd=context / "repo"
        ).stdout
        if submodules
        else None,
    )
    dump(out / "image.json", receipt)
    index(out)
    print(json.dumps(receipt), flush=True)


def pilot(args):
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    try:
        with local_llm(out) as (spec, proxy):
            from repo2rlenv.llm import complete

            proxy.task_id = "pilot"
            response = complete(
                spec,
                system="Write a concise bug report with a title and expected behavior. Do not propose a solution.",
                user="Terminal help output loses the final word when shortened near the character limit. The final word should appear when the text fits.",
                max_tokens=8192,
                temperature=0.6,
            )
            dump(out / "response.json", dataclasses.asdict(response))
            dump(
                out / "settings.json", spec.model_dump() | {"max_tokens": 8192, "temperature": 0.6}
            )
    finally:
        index(out)


def generate(args):
    from repo2rlenv.bootstrap.spec import BootstrapResult, LanguageHint
    from repo2rlenv.pipelines import pr_runtime_validate
    from repo2rlenv.pipelines.commit_runtime import CommitRuntimePipeline
    from repo2rlenv.pipelines.pr_runtime import PRRuntimePipeline
    from repo2rlenv.spec.input import GenerationInput
    from repo2rlenv.spec.options import CommitRuntimeOptions, PRRuntimeOptions

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    logging.getLogger().addHandler(logging.FileHandler(out / "generation.log"))
    image = json.loads(args.image.read_text())
    if image["collection_exit"] != 0:
        raise RuntimeError("Image failed test collection; repair its environment before mining")
    bootstrap = BootstrapResult(
        image_digest=image["image_digest"],
        image_tag=image["image_tag"],
        language=LanguageHint.PYTHON,
        repo=image["repo"],
        ref=image["ref"],
        rebuild_cmds=[],
        # Upstream executes bash -lc, which resets PATH. Always name the venv interpreter.
        test_cmds=["/opt/task-venv/bin/python -m pytest"],
        smoke_passed=image["collection_exit"] == 0,
        iterations=0,
        build_time_sec=0,
        llm_provider="none: deterministic Dockerfile",
    )
    # Delegate unchanged validation, adding durable receipts even for rejected candidates.
    original_validate = pr_runtime_validate.validate_pr

    def observed_validate(**kwargs):
        n = len(list((out / "validation").glob("*.json")))
        path = out / "validation" / f"{n:04d}"
        path.parent.mkdir(exist_ok=True)
        dump(path.with_suffix(".input.json"), {k: v for k, v in kwargs.items() if k != "sandbox"})
        result = original_validate(**kwargs)
        dump(path.with_suffix(".json"), dataclasses.asdict(result))
        return result

    pr_runtime_validate.validate_pr = observed_validate
    start = datetime.now(timezone.utc).isoformat()
    try:
        synthesize = getattr(args, "synthesize", False)
        profile = getattr(args, "prompt_profile", "original")
        if synthesize and profile == "original":
            raise ValueError(
                "Original profile cannot synthesize instructions; use --prompt-profile generated explicitly"
            )
        llm_context = local_llm(out) if synthesize else contextlib.nullcontext((None, None))
        with llm_context as (spec, proxy):
            if proxy:
                proxy.task_id = args.pipeline
            options = dict(
                limit=args.limit,
                until=args.until,
                validation_timeout_sec=args.validation_timeout,
                require_fail_to_pass=True,
                skip_validation=False,
            )
            if args.pipeline == "pr_runtime":
                options.update(
                    max_source_files_per_pr=args.max_source_files,
                    require_new_test_funcs=args.require_new_test_functions,
                )
                opt = PRRuntimeOptions(**options)
                cls = PRRuntimePipeline
            else:
                options.update(
                    clone_depth=200,
                    min_problem_statement_words=5,
                    max_source_files_per_commit=args.max_source_files,
                    max_llm_tokens=8192,
                    llm_temperature=0.6,
                    require_new_test_funcs=args.require_new_test_functions,
                    synthesize_with_llm=synthesize,
                )
                opt = CommitRuntimeOptions(**options)
                cls = CommitRuntimePipeline
            inp = GenerationInput.model_validate(
                dict(
                    repo=dict(url=image["repo"], ref=image["ref"], access="public"),
                    pipeline=dict(name=args.pipeline, options=opt.model_dump(mode="json")),
                    llm=spec.model_dump() if spec else None,
                    bootstrap=dict(platform=image["platform"]),
                    output=dict(
                        destination=str(out / "tasks"),
                        org="local",
                        dataset_name="python-repair-v1",
                        visibility="private",
                    ),
                )
            )
            dump(
                out / "run.json",
                dict(
                    start_utc=start,
                    repo2rlenv_rev=SOURCE_REV,
                    input=inp.model_dump(mode="json"),
                    image=image,
                    effective_test_cmds=bootstrap.test_cmds,
                    workflow_sha256=sha(__file__),
                    lock_sha256=sha(
                        ROOT / "uv.lock"
                        if (ROOT / "uv.lock").exists()
                        else Path(__file__).parent / "uv.lock"
                    ),
                ),
            )
            pipe = cls(inp, opt, bootstrap)
            pipe.set_progress_callback(
                lambda **event: (
                    append(out / "progress.jsonl", event),
                    print(json.dumps(event), flush=True),
                )
            )
            result = pipe.run(out / "native/tasks" if profile == "original" else out / "tasks")
            dump(out / "result.json", dataclasses.asdict(result))
            if profile == "original":
                from original import materialize

                materialize([out / "native"], out / "primary", metadata_dir=None)
            print(json.dumps(dataclasses.asdict(result), default=str), flush=True)
    except BaseException as exc:
        dump(out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        pr_runtime_validate.validate_pr = original_validate
        index(out)


def normalized(text):
    return re.sub(r"\s+", " ", text.lower()).strip()


def patch_features(patch):
    """Old-side source context finds related fixes even when hunk offsets change."""
    paths = set(re.findall(r"^diff --git a/(.*?) b/", patch, re.M)) | set(
        re.findall(r"^\+\+\+ b/(.+)$", patch, re.M)
    )
    changed = {
        line[1:].strip()
        for line in patch.splitlines()
        if line.startswith(("+", "-"))
        and not line.startswith(("+++", "---"))
        and len(line[1:].strip()) >= 12
    }
    return paths, changed


def repair_fingerprint(row):
    paths, changed = patch_features(row["patch"])
    return hashlib.sha256(
        json.dumps([row["repo"].lower(), sorted(paths), sorted(changed)]).encode()
    ).hexdigest()


def leakage(candidate, public):
    reasons = []
    cp, cl = patch_features(candidate["patch"])
    for row in public:
        if row["repo"].lower() != candidate["repo"].lower():
            continue
        why = []
        a, b = normalized(candidate["problem_statement"]), normalized(row["problem_statement"])
        if candidate["base_commit"] == row["base_commit"]:
            why.append("same_base")
        if candidate["patch"].strip() == row["patch"].strip():
            why.append("same_patch")
        if a == b or (
            min(len(a), len(b)) >= 80 and SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.8
        ):
            why.append("similar_issue")
        rp, rl = patch_features(row["patch"])
        if cp & rp and len(cl & rl) >= 2:
            why.append("overlapping_patch_lines_manual_review_required")
        if why:
            reasons.append(dict(public_id=row["instance_id"], reasons=why))
    return reasons


def inspect(args):
    from selection import comparison_rows

    public = comparison_rows(args.comparison_corpus)
    rows = []
    seen = {}
    for run in args.runs:
        for task in sorted((run / "tasks").glob("*/task.toml")):
            path = task.parent
            meta = tomllib.loads(task.read_text())["metadata"]["repo2env"]
            label = meta[meta["pipeline"]]
            patch = (path / "solution/patch.diff").read_text()
            row = dict(
                instance_id=path.name,
                repo=meta["repo"],
                base_commit=meta["ref"],
                problem_statement=(path / "instruction.md").read_bytes().decode(),
                patch=patch,
                pipeline=meta["pipeline"],
                reference=meta.get("reference"),
                task_dir=str(path),
                fail_to_pass=label["fail_to_pass"],
                pass_to_pass=label["pass_to_pass"],
                validation_status=label["validation_status"],
                source_files=sorted(patch_features(patch)[0]),
            )
            row["overlap_evidence"] = leakage(row, public)
            config = tomllib.loads(task.read_text())
            if "original_source" in config["metadata"]:
                row["original_source"] = config["metadata"]["original_source"]
                row["source_snapshot"] = str(
                    Path(run) / "sources" / (row["original_source"]["generated_task"] + ".json")
                )
            key = repair_fingerprint(row)
            row["repair_fingerprint"] = key
            row["duplicate_of"] = seen.get(key)
            seen.setdefault(key, row["instance_id"])
            rows.append(row)
    dump(
        args.out,
        dict(
            comparison_corpus_sha256=sha(args.comparison_corpus)
            if args.comparison_corpus
            else None,
            candidates=rows,
        ),
    )
    print(
        f"{len(rows)} task records; {sum(bool(r['duplicate_of']) for r in rows)} repeated repair fingerprints (including curated derivatives)"
    )


def controls(args):
    args.out.resolve().mkdir(parents=True, exist_ok=False)
    try:
        _controls(args)
    except BaseException as exc:
        if args.out.exists():
            dump(args.out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
            index(args.out)
        raise


def require_image_platform(image, target):
    actual = command(
        ["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image]
    ).stdout.strip()
    if actual != target:
        raise ValueError(f"Image architecture {actual!r} differs from requested {target!r}")
    return actual


def _controls(args):
    """Execute exported Harbor scripts in fresh, offline containers; no host mounts."""
    out = args.out.resolve()
    task = args.task.resolve()
    target_platform = getattr(args, "platform", "linux/arm64")
    meta = tomllib.loads((task / "task.toml").read_text())["metadata"]["repo2env"]
    shutil.copy2(__file__, out / "workflow.py")
    dump(
        out / "run.json",
        dict(
            start_utc=datetime.now(timezone.utc).isoformat(),
            workflow_sha256=sha(__file__),
            tool_lock_sha256=sha(
                ROOT / "uv.lock"
                if (ROOT / "uv.lock").exists()
                else Path(__file__).parent / "uv.lock"
            ),
            python=platform.python_version(),
            host=platform.platform(),
            target_platform=target_platform,
            repo2rlenv_rev=SOURCE_REV,
            official_harness_used=False,
            test_runner="upstream exported Repo2RLEnv verifier",
            limits=dict(
                network="none",
                memory="3g",
                cpus=4,
                pids=256,
                test_timeout_seconds=getattr(args, "test_timeout", 180),
            ),
            task_hashes={str(p.relative_to(task)): sha(p) for p in task.rglob("*") if p.is_file()},
        ),
    )
    image = getattr(args, "image", None) or f"local/repair-task:{task.name.lower()}"
    if not getattr(args, "image", None):
        command(
            [
                "docker",
                "build",
                "--network",
                "none",
                "--platform",
                target_platform,
                "-t",
                image,
                task / "environment",
            ],
            out / "build.log",
            timeout=600,
        )
    else:
        dump(
            out / "provided-image.json",
            dict(
                image=image,
                image_id=command(
                    ["docker", "image", "inspect", "--format", "{{.Id}}", image]
                ).stdout.strip(),
                reason="Use an exact preserved task image; avoid rebuilding through mutable historical bootstrap tags",
            ),
        )
    require_image_platform(image, target_platform)
    results = {}
    isolation = {}
    prediction = getattr(args, "patch", None)
    for condition in ("prediction",) if prediction else ("nop", "oracle", "oracle-repeat"):
        cid = command(
            [
                "docker",
                "run",
                "-d",
                "--platform",
                target_platform,
                "--network",
                "none",
                "--memory",
                "3g",
                "--cpus",
                "4",
                "--pids-limit",
                "256",
                image,
                "sleep",
                "infinity",
            ]
        ).stdout.strip()
        try:
            observed = json.loads(command(["docker", "inspect", cid]).stdout)[0]
            if observed["Mounts"] or observed["HostConfig"]["NetworkMode"] != "none":
                raise ValueError("Control container isolation differs from requested settings")
            base = command(
                ["docker", "exec", "-w", "/workspace", cid, "git", "rev-parse", "HEAD"]
            ).stdout.strip()
            if base != meta["ref"]:
                raise ValueError("Control checkout differs from task base")
            clean = command(
                ["docker", "exec", "-w", "/workspace", cid, "git", "status", "--porcelain"]
            ).stdout
            if clean.strip():
                raise ValueError("Control checkout is not clean before labels")
            isolation[condition] = dict(
                base_commit=base,
                clean_checkout=True,
                mounts=observed["Mounts"],
                network=observed["HostConfig"]["NetworkMode"],
            )
            dump(out / "isolation.json", isolation)
            command(["docker", "exec", cid, "mkdir", "-p", "/tests", "/solution", "/logs/verifier"])
            command(["docker", "cp", str(task / "tests") + "/.", cid + ":/tests"])
            if condition == "prediction":
                command(["docker", "cp", str(prediction.resolve()), cid + ":/prediction.diff"])
                if prediction.read_bytes().strip():
                    applied = command(
                        [
                            "docker",
                            "exec",
                            "-w",
                            "/workspace",
                            cid,
                            "git",
                            "apply",
                            "/prediction.diff",
                        ],
                        out / "prediction-patch.log",
                        check=False,
                    )
                    if applied.returncode:
                        results[condition] = dict(patch_exit=applied.returncode, details=None)
                        continue
            elif condition != "nop":
                command(["docker", "cp", str(task / "solution") + "/.", cid + ":/solution"])
                command(
                    ["docker", "exec", cid, "bash", "/solution/solve.sh"],
                    out / f"{condition}-patch.log",
                )
            r = command(
                ["docker", "exec", cid, "bash", "/tests/test.sh"],
                out / f"{condition}.log",
                timeout=getattr(args, "test_timeout", 180),
                check=False,
            )
            dest = out / condition
            command(["docker", "cp", cid + ":/logs/verifier", dest], check=False)
            details = dest / "reward-details.json"
            results[condition] = dict(
                script_exit=r.returncode,
                details=json.loads(details.read_text()) if details.exists() else None,
            )
        except Exception as exc:
            results[condition] = dict(details=None, error=str(exc), error_type=type(exc).__name__)
        finally:
            command(["docker", "rm", "-f", cid], check=False)
            dump(out / "partial-results.json", results)
    valid = (
        controls_qualify(results)
        if not prediction
        else bool(
            (results["prediction"].get("details") or {}).get("parse_status") == "ok"
            and (results["prediction"].get("details") or {}).get("command_resolved")
        )
    )
    if json.loads((out / "run.json").read_text())["task_hashes"] != {
        str(p.relative_to(task)): sha(p) for p in task.rglob("*") if p.is_file()
    }:
        raise ValueError("Task assets changed during controls")
    dump(
        out / ("evaluation.json" if prediction else "controls.json"),
        dict(
            task_id=task.name,
            repo=meta["repo"],
            results=results,
            qualified=valid,
            end_utc=datetime.now(timezone.utc).isoformat(),
            target_platform=target_platform,
            workflow_sha256=sha(out / "workflow.py"),
            prediction_sha256=sha(prediction) if prediction else None,
            image_id=command(
                ["docker", "image", "inspect", "--format", "{{.Id}}", image]
            ).stdout.strip(),
            task_hashes={str(p.relative_to(task)): sha(p) for p in task.rglob("*") if p.is_file()},
            isolation="fresh containers, network none, 3GiB/4CPU/256PIDs, no host mounts; evaluator copies labels after start",
        ),
    )
    index(out)
    print(json.dumps(dict(task=task.name, qualified=valid, results=results)), flush=True)


def controls_qualify(results):
    """Require consistent counters and outcomes, not only a claimed success flag."""
    totals = None
    for condition in ("nop", "oracle", "oracle-repeat"):
        row = results.get(condition, {})
        d = row.get("details") or {}
        keys = ("tests_parsed", "f2p_total", "p2p_total", "f2p_passed", "p2p_passed")
        if any(type(d.get(k)) is not int or d[k] < 0 for k in keys):
            return False
        if (
            row.get("script_exit") != 0
            or d.get("parse_status") != "ok"
            or d["f2p_total"] <= 0
            or d["p2p_total"] <= 0
            or d["tests_parsed"] < d["f2p_total"] + d["p2p_total"]
            or d["f2p_passed"] > d["f2p_total"]
            or d["p2p_passed"] != d["p2p_total"]
            or d.get("regressions", [])
        ):
            return False
        observed = (d["f2p_total"], d["p2p_total"])
        if totals is not None and observed != totals:
            return False
        totals = observed
        success = condition != "nop"
        if d.get("resolved") is not success or d.get("command_resolved") is not success:
            return False
        if success and (
            d["f2p_passed"] != d["f2p_total"] or d.get("untracked_failed_count", 0) != 0
        ):
            return False
        if not success and d["f2p_passed"] >= d["f2p_total"]:
            return False
    return True


def curate(args):
    """Apply explicit, reviewable editorial changes; never mutate generated originals."""
    import tomli_w

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    for edit in json.loads(args.edits.read_text())["tasks"]:
        source = ROOT / edit["source_task"]
        dest = out / "tasks" / (source.name + "-reviewed")
        shutil.copytree(source, dest)
        config = tomllib.loads((source / "task.toml").read_text())
        instruction = f"# {edit['title']}\n\n{edit['problem_statement']}\n\nModify the repository to resolve this behavior."
        (dest / "instruction.md").write_text(instruction + "\n")
        config["task"]["name"] += "-reviewed"
        config["task"]["description"] = edit["title"]
        config["metadata"]["local_curation"] = dict(
            method="explicit editorial symptom-only rewrite",
            original_task=source.name,
            original_task_toml_sha256=sha(source / "task.toml"),
            original_instruction_sha256=sha(source / "instruction.md"),
            edits_sha256=sha(args.edits),
            reason=edit["reason"],
        )
        config["metadata"]["repo2env"]["content_hash"] = (
            "sha256:"
            + hashlib.sha256(
                (instruction + "\n").encode() + b"\0" + (dest / "solution/patch.diff").read_bytes()
            ).hexdigest()
        )
        (dest / "task.toml").write_bytes(tomli_w.dumps(config).encode())
        # The only differences must be task metadata and the instruction.
        for path in source.rglob("*"):
            if path.is_file() and path.name not in ("task.toml", "instruction.md"):
                if sha(path) != sha(dest / path.relative_to(source)):
                    raise ValueError("Curated task asset changed")
    dump(
        out / "curation.json",
        dict(
            edits_sha256=sha(args.edits),
            task_count=len(json.loads(args.edits.read_text())["tasks"]),
        ),
    )
    index(out)


def export(args):
    """Make separately scoped agent inputs and evaluator bundles after editorial review."""
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    candidates = json.loads(args.candidates.read_text())["candidates"]
    reviews = json.loads(args.review.read_text())["tasks"]
    by_id = {r["instance_id"]: r for r in candidates}
    accepted = []
    for review in reviews:
        if review["disposition"] != "accept":
            continue
        row = by_id[review["instance_id"]]
        control = json.loads(Path(review["controls"]).read_text())
        if control["task_id"] != row["instance_id"] or not controls_qualify(control["results"]):
            raise ValueError(f"Controls do not qualify: {row['instance_id']}")
        source = Path(row["task_dir"])
        actual = {str(p.relative_to(source)): sha(p) for p in source.rglob("*") if p.is_file()}
        if actual != control["task_hashes"]:
            raise ValueError("Task changed since validation")
        if (source / "instruction.md").read_bytes().decode() != row["problem_statement"]:
            raise ValueError("Candidate instruction differs from validated task")
        if getattr(args, "prompt_profile", "legacy_curated") == "original":
            from original import source_text

            snapshot = Path(row["source_snapshot"])
            if sha(snapshot) != row["original_source"]["snapshot_sha256"]:
                raise ValueError("Original source snapshot changed")
            if source_text(json.loads(snapshot.read_bytes()))[0] != row["problem_statement"]:
                raise ValueError("Original profile must preserve exact source wording")
            dest = out / "provenance/original-sources" / (row["instance_id"] + ".json")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(snapshot, dest)
        fingerprint = repair_fingerprint(row)
        if any(
            r["family"] == review["family"] or r["repair_fingerprint"] == fingerprint
            for r in accepted
        ):
            raise ValueError("Related/duplicate tasks must not both be accepted")
        shutil.copytree(source, out / "evaluator-tasks" / row["instance_id"])
        # Deliberate allowlist: no reference, hidden test IDs, patch or solution metadata.
        agent = {k: row[k] for k in ("instance_id", "repo", "base_commit", "problem_statement")}
        append(out / "agent-inputs.jsonl", agent)
        accepted.append(
            dict(
                instance_id=row["instance_id"],
                family=review["family"],
                repair_fingerprint=fingerprint,
                repo=row["repo"],
                base_commit=row["base_commit"],
                reference=row["reference"],
                intent=review.get("intent", "unclassified"),
                original_source=row.get("original_source"),
                f2p=len(row["fail_to_pass"]),
                p2p=len(row["pass_to_pass"]),
                task_hashes=actual,
            )
        )
    images = sorted(
        {
            re.search(
                r"^FROM (\S+)",
                (out / "evaluator-tasks" / r["instance_id"] / "environment/Dockerfile").read_text(),
                re.M,
            )[1]
            for r in accepted
        }
    )
    tooling = out / "provenance/tooling"
    tooling.mkdir(parents=True, exist_ok=True)
    for source in Path(__file__).parent.iterdir():
        if source.is_file():
            shutil.copy2(source, tooling / source.name)
    shutil.copy2(args.review, out / "provenance/review.json")
    shutil.copy2(args.candidates, out / "provenance/candidates.json")
    if getattr(args, "include_images", False):
        command(
            ["docker", "image", "save", "-o", out / "bootstrap-images.tar", *images], timeout=600
        )
    dump(
        out / "manifest.json",
        dict(
            name=getattr(args, "name", "python-repair-external-v1"),
            role="external development only",
            prompt_profile=getattr(args, "prompt_profile", "legacy_curated"),
            repo2rlenv_rev=SOURCE_REV,
            accepted=accepted,
            candidates_sha256=sha(args.candidates),
            bootstrap_images=images,
            reviews_sha256=sha(args.review),
            comparison_corpus_sha256=json.loads(args.candidates.read_text())[
                "comparison_corpus_sha256"
            ],
            created_utc=datetime.now(timezone.utc).isoformat(),
        ),
    )
    index(out)
    print(f"Exported {len(accepted)} reviewed tasks to {out}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    b = sub.add_parser("build")
    b.add_argument("--repo", required=True)
    b.add_argument("--source", type=Path, required=True)
    b.add_argument("--dependencies", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--system-package", action="append", default=[])
    b.add_argument("--platform", choices=["linux/arm64", "linux/amd64"], default="linux/amd64")
    b.add_argument("--module", action="append", default=[])
    b.add_argument(
        "--submodules",
        action="store_true",
        help="Initialize pinned fixture submodules; use a per-task-base bootstrap",
    )
    b.set_defaults(func=build)
    pi = sub.add_parser("pilot")
    pi.add_argument("--out", type=Path, required=True)
    pi.set_defaults(func=pilot)
    g = sub.add_parser("generate")
    g.add_argument("--image", type=Path, required=True)
    g.add_argument("--pipeline", choices=["pr_runtime", "commit_runtime"], required=True)
    g.add_argument("--limit", type=int, default=30)
    g.add_argument("--until", required=True, help="Explicit merged-date cutoff, YYYY-MM-DD")
    g.add_argument("--validation-timeout", type=int, default=180)
    g.add_argument("--out", type=Path, required=True)
    g.add_argument("--prompt-profile", choices=["original", "generated"], default="original")
    g.add_argument("--max-source-files", type=int, default=50)
    g.add_argument("--require-new-test-functions", action="store_true")
    g.add_argument(
        "--synthesize",
        action="store_true",
        help="Explicit generated-profile local Qwen ablation only",
    )
    g.set_defaults(func=generate)
    i = sub.add_parser("inspect")
    i.add_argument("--runs", type=Path, nargs="+", required=True)
    i.add_argument(
        "--comparison-corpus", type=Path, help="Optional overlap annotation; no automatic exclusion"
    )
    i.add_argument("--out", type=Path, required=True)
    i.set_defaults(func=inspect)
    c = sub.add_parser("controls")
    c.add_argument("--task", type=Path, required=True)
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--platform", choices=["linux/arm64", "linux/amd64"], default="linux/amd64")
    c.add_argument("--image", help="Exact preserved task image ID/tag; bypass environment rebuild")
    c.add_argument(
        "--test-timeout", type=int, default=600, help="Outer native test-script limit in seconds"
    )
    c.set_defaults(func=controls)
    e = sub.add_parser("export")
    e.add_argument("--candidates", type=Path, required=True)
    e.add_argument("--review", type=Path, required=True)
    e.add_argument("--out", type=Path, required=True)
    e.add_argument("--include-images", action="store_true")
    e.add_argument("--name", default="python-software-change-original-v1")
    e.add_argument("--prompt-profile", choices=["original", "legacy_curated"], default="original")
    e.set_defaults(func=export)
    cu = sub.add_parser("curate")
    cu.add_argument("--edits", type=Path, required=True)
    cu.add_argument("--out", type=Path, required=True)
    cu.set_defaults(func=curate)
    ev = sub.add_parser("evaluate")
    ev.add_argument("--task", type=Path, required=True)
    ev.add_argument("--patch", type=Path, required=True)
    ev.add_argument("--out", type=Path, required=True)
    ev.add_argument("--image", help="Exact preserved task image ID/tag; bypass environment rebuild")
    ev.add_argument("--platform", choices=["linux/arm64", "linux/amd64"], default="linux/amd64")
    ev.add_argument(
        "--test-timeout", type=int, default=600, help="Outer native test-script limit in seconds"
    )
    ev.set_defaults(func=controls)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
