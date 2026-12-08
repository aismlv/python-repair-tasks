"""Bounded, resumable Python task mining and executable validation."""

from __future__ import annotations

import argparse
import ast
import contextlib
import dataclasses
import hashlib
import io
import json
import platform
import re
import shutil
import subprocess
import tarfile
import time
import tomllib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from workflow import (
    ROOT,
    SOURCE_REV,
    command,
    controls,
    controls_qualify,
    dump,
    index,
    leakage,
    sha,
)

SEED = "python-repair-tasks-v1"
STRATA = []


def rank(value):
    return hashlib.sha256((SEED + ":" + value).encode()).hexdigest()


def date_bucket(value):
    for name, start, end, _ in STRATA:
        if start <= (value or "")[:10] <= end:
            return name
    return "outside"


def quotas(n):
    if len(STRATA) == 1:
        return {STRATA[0][0]: n}
    raise ValueError("Discovery requires an explicit date range")


def gh_json(endpoint):
    return json.loads(command(["gh", "api", endpoint], timeout=90).stdout)


def discover(args):
    """Search merged dates server-side (upstream client only scans newest 3*limit)."""
    global STRATA
    if args.after >= args.until:
        raise ValueError("--after must precede --until")
    STRATA = [("all", args.after, args.until, 1.0)]
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    shutil.copy2(__file__, out / "expansion.py")
    dump(
        out / "run.json",
        dict(
            start_utc=datetime.now(timezone.utc).isoformat(),
            script_sha256=sha(__file__),
            repos=args.repos,
            limit=args.limit,
            strata=STRATA,
        ),
    )
    records = []
    previous = set()
    for path in getattr(args, "previous", []):
        previous.update(r["url"] for r in json.loads(path.read_text())["candidates"])
    try:
        for repo in args.repos:
            for name, start, end, _ in STRATA:
                query = f"repo:{repo} is:pr is:merged merged:{start}..{end}"
                # One extra page is not fetched just to fill a filtered quota.
                remaining = quotas(args.limit)[name]
                page = 1
                while remaining:
                    count = min(100, remaining)
                    # Keep page size fixed so a short last page never changes offsets.
                    raw = command(
                        [
                            "gh",
                            "api",
                            "--method",
                            "GET",
                            "search/issues",
                            "-f",
                            "q=" + query,
                            "-f",
                            "sort=updated",
                            "-f",
                            "order=desc",
                            "-f",
                            "per_page=100",
                            "-f",
                            "page=" + str(page),
                        ],
                        timeout=90,
                    ).stdout
                    payload = json.loads(raw)
                    dump(
                        out / repo.replace("/", "__") / (name + f".page{page}.search.json"), payload
                    )
                    for item in payload["items"][:count]:
                        if item["html_url"] not in previous:
                            records.append(
                                dict(
                                    repo=repo,
                                    number=item["number"],
                                    stratum=name,
                                    url=item["html_url"],
                                    search_total=payload["total_count"],
                                )
                            )
                    remaining -= count
                    if len(payload["items"]) < 100:
                        break
                    page += 1
        dump(
            out / "discovery.json",
            dict(
                seed=SEED,
                strata=STRATA,
                requested_per_repo=args.limit,
                retrieved_search_rows=sum(
                    len(json.loads(p.read_text())["items"]) for p in out.glob("*/*.search.json")
                ),
                fetched=len(records),
                previous_discovery_hashes={str(p): sha(p) for p in getattr(args, "previous", [])},
                incomplete_search=any(
                    json.loads(p.read_text()).get("incomplete_results")
                    for p in out.glob("*/*.search.json")
                ),
                candidates=records,
            ),
        )
    finally:
        index(out)


def patch_sections(patch):
    sections = []
    for part in re.split(r"(?m)^diff --git ", patch)[1:]:
        text = "diff --git " + part
        old = re.search(r"(?m)^--- (?:a/)?(.+)$", text)
        new = re.search(r"(?m)^\+\+\+ (?:b/)?(.+)$", text)
        if old and new:
            sections.append((old[1], new[1], text))
    return sections


def apply_section(base, section):
    """Strict in-memory unified application; never execute or import candidate code."""
    lines = base.splitlines(keepends=True)
    output, old_changed, new_changed = [], set(), set()
    cursor = 0
    hunks = list(re.finditer(r"(?m)^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@[^\n]*\n", section))
    if not hunks:
        raise ValueError("No textual hunks")
    for i, match in enumerate(hunks):
        start = int(match[1]) - (int(match[1]) > 0)
        if start < cursor:
            raise ValueError("Overlapping hunks")
        output.extend(lines[cursor:start])
        cursor = start
        body = section[match.end() : hunks[i + 1].start() if i + 1 < len(hunks) else len(section)]
        changes = body.splitlines(keepends=True)
        consumed = added = 0
        for j, line in enumerate(changes):
            if line.startswith("\\ No newline"):
                continue
            if not line or line[0] not in " +-":
                raise ValueError("Unexpected diff record")
            value = line[1:]
            if j + 1 < len(changes) and changes[j + 1].startswith("\\ No newline"):
                value = value.removesuffix("\n")
            if line[0] in " -":
                if cursor >= len(lines) or lines[cursor] != value:
                    raise ValueError("Diff context differs from base")
                if line[0] == "-":
                    old_changed.add(cursor + 1)
                cursor += 1
                consumed += 1
            if line[0] in " +":
                if line[0] == "+":
                    new_changed.add(len(output) + 1)
                output.append(value)
                added += 1
        if consumed != int(match[2] if match[2] is not None else 1) or added != int(
            match[4] if match[4] is not None else 1
        ):
            raise ValueError("Hunk count mismatch")
    output.extend(lines[cursor:])
    return "".join(output), old_changed, new_changed


def touched_scope(source, changed):
    tree = ast.parse(source)
    async_lines, function_lines = set(), set()
    wrapper = False
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            span = set(range(start, node.end_lineno + 1))
            function_lines |= span
            if isinstance(node, ast.AsyncFunctionDef):
                async_lines |= span
            elif changed & span and any(
                isinstance(child, ast.AsyncFunctionDef) for child in ast.walk(node)
            ):
                wrapper = True
    return bool(changed & async_lines), bool(changed - function_lines), bool(async_lines), wrapper


def classify(patch, read_base):
    files, errors, async_edit, outside = [], [], False, False
    for part in re.split(r"(?m)^diff --git ", patch)[1:]:
        header = part.splitlines()[0]
        if re.search(r'\.pyi?(?:"|\s|$)', header) and not patch_sections("diff --git " + part):
            errors.append(dict(path=header, error="Python diff lacks textual old/new headers"))
    for old, new, section in patch_sections(patch):
        path = new if new != "/dev/null" else old
        if path.endswith(('.py"', '.pyi"')):
            errors.append(
                dict(path=path, error="Quoted Python path needs explicit decoding/review")
            )
            continue
        if not path.endswith((".py", ".pyi")):
            files.append(dict(path=path, kind="non_python"))
            continue
        try:
            base = "" if old == "/dev/null" else read_base(old)
            fixed, deleted, added = apply_section(base, section)
            a, b = touched_scope(base, deleted), touched_scope(fixed, added)
            async_edit |= a[0] or b[0]
            outside |= a[1] or b[1]
            files.append(
                dict(
                    path=path,
                    kind="async_edit" if a[0] or b[0] else "sync_edit",
                    module_or_class_scope=a[1] or b[1],
                    module_contains_async=a[2] or b[2],
                    lexical_async_wrapper_change=a[3] or b[3],
                    base_sha256=hashlib.sha256(base.encode()).hexdigest(),
                    fixed_sha256=hashlib.sha256(fixed.encode()).hexdigest(),
                )
            )
        except (ValueError, SyntaxError, UnicodeError, RuntimeError) as exc:
            errors.append(dict(path=path, error=str(exc)))
    if not files and not errors:
        errors.append(dict(error="No classifiable textual source diff"))
    status = (
        "async_edit"
        if async_edit
        else "unknown"
        if errors or not any(f["kind"] == "sync_edit" for f in files)
        else "synchronous"
    )
    return dict(
        status=status,
        module_or_class_scope=outside,
        files=files,
        errors=errors,
        caveat="Synchronous edits do not establish async-free execution.",
    )


def fingerprint(repo, patch):
    # Ignore diff metadata/context/offsets, retain order, multiplicity and short edits.
    edits = [
        (
            new if new != "/dev/null" else old,
            [
                line
                for line in text.splitlines()
                if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
            ],
        )
        for old, new, text in patch_sections(patch)
    ]
    if not edits:
        raise ValueError("No textual edits for deduplication")
    return hashlib.sha256(
        json.dumps([repo.lower(), sorted(edits)], sort_keys=True).encode()
    ).hexdigest()


class NonPublicRepository(ValueError):
    """Authenticated source access must not be mistaken for public content."""


def require_public_source(source):
    repository = source.get("base", {}).get("repo", {})
    if repository.get("private") is not False or repository.get("visibility") not in (
        None,
        "public",
    ):
        raise NonPublicRepository("Source repository must be explicitly public")


def inspect_discovery(args):
    """Freeze source payloads/diffs and dispositions; safe to resume after interruption."""
    from repo2rlenv.pipelines.pr_runtime import PRRuntimePipeline, split_patch_and_test_patch
    from repo2rlenv.spec.options import PRRuntimeOptions

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    discovery = json.loads(args.discovery.read_text())
    receipt = dict(
        discovery_sha256=sha(args.discovery),
        comparison_corpus_sha256=sha(args.comparison_corpus) if args.comparison_corpus else None,
        repo2rlenv_rev=SOURCE_REV,
        script_sha256=sha(__file__),
        policy="original, no word/new-test-function filter, max50 source files",
    )
    if (out / "catalog.json").exists():
        raise ValueError("Completed inspection is immutable; use a new version")
    if (out / "inputs.json").exists():
        previous = json.loads((out / "inputs.json").read_text())
        if {k: v for k, v in previous.items() if k != "script_sha256"} != {
            k: v for k, v in receipt.items() if k != "script_sha256"
        }:
            raise ValueError("Resume inputs changed; use a new version")
    else:
        dump(out / "inputs.json", receipt)
    tooling = out / "tooling" / receipt["script_sha256"]
    tooling.mkdir(parents=True, exist_ok=True)
    shutil.copy2(__file__, tooling / "expansion.py")
    from selection import comparison_rows

    public = comparison_rows(args.comparison_corpus)
    filt = object.__new__(PRRuntimePipeline)
    filt.options = PRRuntimeOptions(
        require_new_test_funcs=False, min_problem_statement_words=0, max_source_files_per_pr=50
    )
    from repo2rlenv.github import PullRequestSummary

    rows = []
    try:
        for record in discovery["candidates"]:
            repo, number = record["repo"], record["number"]
            dest = out / repo.replace("/", "__") / str(number)
            dest.mkdir(parents=True, exist_ok=True)
            if (dest / "record.json").exists():
                cached = json.loads((dest / "record.json").read_text())
                if cached.get("disposition") == "eligible":
                    require_public_source(json.loads(Path(cached["source_snapshot"]).read_text()))
                    cached["source_access"] = "public"
                rows.append(cached)
                continue
            started = time.monotonic()
            row = dict(record, inspected_utc=datetime.now(timezone.utc).isoformat())
            try:
                source_path = dest / "source.json"
                source = (
                    json.loads(source_path.read_text())
                    if source_path.exists()
                    else gh_json(f"repos/{repo}/pulls/{number}")
                )
                require_public_source(source)
                row["source_access"] = "public"
                if not source_path.exists():
                    dump(source_path, source)
                if not (dest / "change.diff").exists():
                    (dest / "change.diff").write_text(
                        command(
                            ["gh", "pr", "diff", str(number), "--repo", repo], timeout=90
                        ).stdout
                    )
                diff = (dest / "change.diff").read_text()
                patch, tests = split_patch_and_test_patch(diff)
                (dest / "source.diff").write_text(patch)
                (dest / "tests.diff").write_text(tests)
                text = source["title"] + "\n\n" + (source["body"] or "")
                summary = dict(
                    number=number,
                    title=source["title"],
                    body=source["body"] or "",
                    state=source["state"],
                    merged_at=source["merged_at"],
                    base_ref=source["base"]["ref"],
                    base_sha=source["base"]["sha"],
                    head_sha=source["head"]["sha"],
                    is_draft=source["draft"],
                    url=source["html_url"],
                    changed_files=[
                        new if new != "/dev/null" else old for old, new, _ in patch_sections(diff)
                    ],
                )
                row.update(
                    summary=summary,
                    source_snapshot=str(dest / "source.json"),
                    snapshot_sha256=sha(dest / "source.json"),
                    problem_statement=text,
                    instruction_sha256=hashlib.sha256(text.encode()).hexdigest(),
                    merged_at=source["merged_at"],
                    base_commit=summary["base_sha"],
                )
                reason = filt._pre_filter(PullRequestSummary(**summary))
                reason = reason or (
                    "outside_date_stratum"
                    if not any(
                        start <= source["merged_at"][:10] <= end and name == record["stratum"]
                        for name, start, end, _ in discovery["strata"]
                    )
                    else None
                )
                reason = reason or (
                    "empty_source_patch"
                    if not patch.strip()
                    else "no_test_patch"
                    if not tests.strip()
                    else None
                )
                reason = (
                    reason
                    or filt._structural_quality_filter(patch, tests)
                    or filt._lite_filter(PullRequestSummary(**summary), patch)
                )
                if not reason:
                    checkout = args.sources / repo.replace("/", "__")

                    def read_base(path):
                        return command(
                            ["git", "show", summary["base_sha"] + ":" + path], cwd=checkout
                        ).stdout

                    row["async_classification"] = classify(patch, read_base)
                    row["repair_fingerprint"] = fingerprint(repo, patch)
                    row["overlap_evidence"] = leakage(
                        dict(
                            repo=repo,
                            patch=patch,
                            base_commit=summary["base_sha"],
                            problem_statement=text,
                        ),
                        public,
                    )
                row.update(disposition="eligible" if not reason else "excluded", reason=reason)
            except NonPublicRepository:
                row.update(
                    disposition="excluded",
                    reason="non_public_repository",
                    source_access="nonpublic",
                )
            except Exception as exc:
                row.update(disposition="error", reason=type(exc).__name__, error=str(exc))
            row["elapsed_seconds"] = time.monotonic() - started
            dump(dest / "record.json", row)
            rows.append(row)
            print(f"{repo}#{number}: {row['disposition']} {row.get('reason')}", flush=True)
        # Deduplicate only after collection so input order cannot change the survivor.
        seen = {}
        for row in sorted(rows, key=lambda r: rank(r["url"])):
            if row["disposition"] != "eligible":
                continue
            key = row["repair_fingerprint"]
            if key in seen:
                row.update(disposition="duplicate", duplicate_of=seen[key])
            else:
                seen[key] = row["url"]
        dump(
            out / "catalog.json",
            dict(
                inputs=receipt,
                counts=dict(Counter(r["disposition"] for r in rows)),
                candidates=rows,
            ),
        )
    finally:
        index(out)


def footprint(source, ref, library_paths):
    counts = Counter()
    # git archive reads tracked blobs without checking out, importing or executing them.
    raw = subprocess.run(
        ["git", "archive", ref], cwd=source, capture_output=True, check=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for member in archive:
            path = member.name
            if member.isfile() and path.endswith(".py"):
                group = (
                    "tests"
                    if any(p in path.split("/") for p in ("tests", "test", "testing"))
                    else "docs_examples"
                    if any(p in path.split("/") for p in ("examples", "docs", "doc", "docs_src"))
                    else "library"
                    if any(path.startswith(p.rstrip("/") + "/") for p in library_paths)
                    else "other"
                )
                counts[group] += len(
                    archive.extractfile(member)
                    .read()
                    .decode("utf-8", errors="replace")
                    .splitlines()
                )
    return dict(counts, all_python=sum(counts.values()))


def mine(args):
    """Run native generator/verifier on frozen selected inputs, in offline Docker."""
    from repo2rlenv.bootstrap.docker import DockerSandbox
    from repo2rlenv.bootstrap.spec import BootstrapResult, LanguageHint
    from repo2rlenv.github import PullRequestSummary
    from repo2rlenv.pipelines import pr_runtime as native
    from repo2rlenv.pipelines import pr_runtime_validate
    from repo2rlenv.spec.input import GenerationInput
    from repo2rlenv.spec.options import PRRuntimeOptions

    from original import materialize

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    image = json.loads(args.image.read_text())
    if image["collection_exit"] != 0:
        raise ValueError("Bootstrap collection failed")
    catalog = json.loads(args.catalog.read_text())
    finished = set()
    for run in args.previous:
        if (run / "progress.jsonl").exists():
            for line in (run / "progress.jsonl").read_text().splitlines():
                event = json.loads(line)
                if event["outcome"] in ("emit", "skip"):
                    finished.add(event["name"])
    rows = [
        r
        for r in catalog["candidates"]
        if r["repo"].lower() == image["repo"].lower()
        and r["disposition"] == "eligible"
        and f"{r['repo']}#{r['number']}" not in finished
        and f"{r['repo'].replace('/', '__')}-{r['number']}" not in finished
    ][: args.limit]
    for row in rows:
        require_public_source(json.loads(Path(row["source_snapshot"]).read_text()))
    if not rows:
        dump(out / "result.json", dict(emitted=0, reason="no unprocessed eligible inputs"))
        index(out)
        return
    lookup = {r["number"]: r for r in rows}

    class FrozenProvider:
        def list_merged_prs(self, *a, **kw):
            return [PullRequestSummary(**r["summary"]) for r in rows]

        def fetch_pr_diff(self, owner, name, number, **kw):
            return (Path(lookup[number]["source_snapshot"]).parent / "change.diff").read_text()

        def fetch_issue(self, *a, **kw):
            return None  # Primary reports are materialized from frozen PRs, never rewritten.

    class OfflinePipeline(native.PRRuntimePipeline):
        def _start_validation_sandbox(self):
            cid = command(
                [
                    "docker",
                    "run",
                    "-d",
                    "--network",
                    "none",
                    "--memory",
                    "3g",
                    "--cpus",
                    "4",
                    "--pids-limit",
                    "256",
                    image["image_tag"],
                    "sleep",
                    "infinity",
                ]
            ).stdout.strip()
            return DockerSandbox(cid, "/workspace", image["platform"])

    options = PRRuntimeOptions(
        limit=len(rows),
        until=max(r["merged_at"][:10] for r in rows),
        require_new_test_funcs=False,
        min_problem_statement_words=0,
        max_source_files_per_pr=50,
        require_fail_to_pass=True,
        skip_validation=False,
        validation_timeout_sec=getattr(args, "validation_timeout", 180),
    )
    inp = GenerationInput.model_validate(
        dict(
            repo=dict(url=image["repo"], ref=image["ref"], access="public"),
            pipeline=dict(name="pr_runtime", options=options.model_dump(mode="json")),
            bootstrap=dict(platform=image["platform"]),
            output=dict(
                destination=str(out / "native/tasks"),
                org="local",
                dataset_name="python-repair-tasks",
                visibility="private",
            ),
        )
    )
    bootstrap = BootstrapResult(
        image_digest=image["image_digest"],
        image_tag=image["image_tag"],
        language=LanguageHint.PYTHON,
        repo=image["repo"],
        ref=image["ref"],
        test_cmds=["/opt/task-venv/bin/python -m pytest"],
        rebuild_cmds=[],
        smoke_passed=True,
        iterations=0,
        build_time_sec=0,
        llm_provider="none",
    )
    dump(
        out / "run.json",
        dict(
            start_utc=datetime.now(timezone.utc).isoformat(),
            image=image,
            catalog_sha256=sha(args.catalog),
            repo2rlenv_rev=SOURCE_REV,
            script_sha256=sha(__file__),
            settings=inp.model_dump(mode="json"),
            selected=rows,
            previous=[str(p) for p in args.previous],
            no_llm=True,
        ),
    )
    original_provider, original_validate = native.provider_for, pr_runtime_validate.validate_pr
    snapshots = out / "frozen-sources"
    snapshots.mkdir()
    for row in rows:
        shutil.copy2(
            row["source_snapshot"],
            snapshots / (row["repo"].replace("/", "__") + "-" + str(row["number"]) + ".json"),
        )
    tooling = out / "tooling"
    tooling.mkdir()
    for source in Path(__file__).parent.iterdir():
        if source.is_file():
            shutil.copy2(source, tooling / source.name)

    def observed(**kwargs):
        n = len(list((out / "validation").glob("*.input.json")))
        path = out / "validation" / f"{n:04d}"
        dump(path.with_suffix(".input.json"), {k: v for k, v in kwargs.items() if k != "sandbox"})
        result = original_validate(**kwargs)
        dump(path.with_suffix(".json"), dataclasses.asdict(result))
        return result

    try:
        native.provider_for = lambda _: FrozenProvider()
        pr_runtime_validate.validate_pr = observed
        pipe = OfflinePipeline(inp, options, bootstrap)

        def progress(**event):
            from workflow import append

            append(out / "progress.jsonl", event)
            print(json.dumps(event), flush=True)

        pipe.set_progress_callback(progress)
        result = pipe.run(out / "native/tasks")
        dump(out / "result.json", dataclasses.asdict(result))
        materialize([out / "native"], out / "primary", snapshots)
    except BaseException as exc:
        dump(out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        native.provider_for, pr_runtime_validate.validate_pr = original_provider, original_validate
        index(out)


def composition(rows):
    fields = (
        "repo",
        "family",
        "intent",
        "length_bucket",
        "date_stratum",
        "patch_files_bucket",
        "patch_lines_bucket",
        "size_bucket",
    )
    report = {
        field: dict(sorted(Counter(str(r.get(field, "unknown")) for r in rows).items()))
        for field in fields
    }
    report["joint_intent_length_date"] = dict(
        sorted(
            Counter(
                "|".join(
                    str(r.get(k, "unknown")) for k in ("intent", "length_bucket", "date_stratum")
                )
                for r in rows
            ).items()
        )
    )
    return report


def collect(args):
    args.out.mkdir(parents=True, exist_ok=False)
    shutil.copy2(__file__, args.out / "expansion.py")
    dump(
        args.out / "run.json",
        dict(
            start_utc=datetime.now(timezone.utc).isoformat(),
            script_sha256=sha(__file__),
            tool_lock_sha256=sha(ROOT / "uv.lock"),
            python=platform.python_version(),
            host=platform.platform(),
            repo2rlenv_rev=SOURCE_REV,
            inputs={
                k: sha(getattr(args, k)) if getattr(args, k, None) else None
                for k in ("inspection", "comparison_corpus", "policy")
            },
            annotations_sha256=sha(args.annotations) if args.annotations else None,
            runs=[str(p) for p in args.runs],
            no_code_execution=True,
        ),
    )
    try:
        _collect(args)
    except BaseException as exc:
        dump(args.out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        index(args.out)


def _collect(args):
    """Assemble immutable task/control evidence, retaining qualified surplus and gaps."""
    from metrics import describe

    inspection = json.loads(args.inspection.read_text())
    by_url = {r["url"]: r for r in inspection["candidates"]}
    annotations = json.loads(args.annotations.read_text())["tasks"] if args.annotations else {}
    policy = json.loads(args.policy.read_text())
    from selection import comparison_rows

    public = comparison_rows(args.comparison_corpus)
    rows = []
    reviews = []
    for run in args.runs:
        for config_path in sorted((run / "primary/tasks").glob("*/task.toml")):
            task = config_path.parent
            config = tomllib.loads(config_path.read_text())
            meta = config["metadata"]["repo2env"]
            label = meta[meta["pipeline"]]
            original = config["metadata"]["original_source"]
            source = by_url[meta["reference"]]
            patch = (task / "solution/patch.diff").read_text()
            text = (task / "instruction.md").read_bytes().decode()
            checkout = args.sources / meta["repo"].replace("/", "__")
            audited_async = classify(
                patch,
                lambda path: (
                    command(["git", "show", meta["ref"] + ":" + path], cwd=checkout).stdout
                ),
            )
            row = dict(
                instance_id=task.name,
                repo=meta["repo"],
                base_commit=meta["ref"],
                task_dir=str(task.resolve()),
                problem_statement=text,
                patch=patch,
                reference=meta["reference"],
                source_snapshot=source["source_snapshot"],
                original_source=original,
                fail_to_pass=label["fail_to_pass"],
                pass_to_pass=label["pass_to_pass"],
                async_classification=audited_async,
                screening_async_classification=source.get("async_classification"),
                merged_at=source["merged_at"],
                repair_fingerprint=fingerprint(meta["repo"], patch),
                overlap_evidence=leakage(
                    dict(
                        repo=meta["repo"],
                        patch=patch,
                        base_commit=meta["ref"],
                        problem_statement=text,
                    ),
                    public,
                ),
            )
            structure = describe(text, patch)
            measured = footprint(
                args.sources / meta["repo"].replace("/", "__"),
                meta["ref"],
                policy["library_paths"][meta["repo"]],
            )
            annotation = annotations.get(task.name, {})
            control_path = args.controls / task.name / "controls.json"
            control = json.loads(control_path.read_text()) if control_path.exists() else {}
            functional = controls_qualify(control.get("results", {}))
            isolation_error = None
            qualified = False
            if functional:
                from isolation import validate_receipt

                try:
                    validate_receipt(
                        task,
                        control_path,
                        Path(row["source_snapshot"]),
                        [control_path.parent / "source-isolation.json"],
                    )
                    qualified = True
                except (ValueError, OSError, KeyError) as exc:
                    isolation_error = str(exc)
            review = dict(
                instance_id=task.name,
                repo=meta["repo"],
                family=annotation.get("family", row["repair_fingerprint"]),
                intent=annotation.get("intent", "unclassified"),
                editorial_review=annotation,
                disposition="eligible"
                if qualified and annotation
                else "review_pending"
                if qualified
                else "isolation_failed"
                if functional
                else "control_failed"
                if control or (control_path.parent / "failure.json").exists()
                else "control_pending",
                controls=str(control_path),
                qualified=qualified,
                functional_controls_qualified=functional,
                isolation_error=isolation_error,
                structure=structure,
                codebase_size=measured,
                length_bucket=structure["length_bucket"],
                date_stratum=source.get("stratum", date_bucket(source["merged_at"])),
                patch_files_bucket="1"
                if structure["patch_files"] == 1
                else "2-4"
                if structure["patch_files"] <= 4
                else "5+",
                patch_lines_bucket="1-20"
                if structure["changed_lines"] <= 20
                else "21-127"
                if structure["changed_lines"] <= 127
                else "128+",
                size_bucket="under5k"
                if measured.get("library", 0) < 5000
                else "5k-30k"
                if measured["library"] <= 30000
                else "over30k",
            )
            rows.append(row)
            reviews.append(review)
    if len({r["instance_id"] for r in rows}) != len(rows):
        raise ValueError("Repeated task ID in runs")
    dump(
        args.out / "candidates.json",
        dict(
            comparison_corpus_sha256=sha(args.comparison_corpus)
            if args.comparison_corpus
            else None,
            inspection_sha256=sha(args.inspection),
            candidates=rows,
        ),
    )
    provenance = {
        name: dict(path=str(path.resolve()), sha256=sha(path))
        for name, path in [
            ("inspection", args.inspection),
            ("policy", args.policy),
            ("run_manifest", getattr(args, "run_manifest", None)),
            ("environments", getattr(args, "environments", None)),
        ]
        if path
    }
    dump(args.out / "review.json", dict(tasks=reviews, provenance=provenance))
    dump(
        args.out / "report.json",
        dict(
            emitted=len(rows),
            qualified=sum(r["qualified"] for r in reviews),
            synchronous_qualified=sum(
                r["qualified"] and rows[i]["async_classification"]["status"] == "synchronous"
                for i, r in enumerate(reviews)
            ),
            reviewed_eligible=sum(r["disposition"] == "eligible" for r in reviews),
            composition=composition(reviews),
            dispositions=dict(Counter(r["disposition"] for r in reviews)),
            interpretation="Control-qualified environments are not successful solver trajectories. Unknown intent is not a bug label.",
        ),
    )
    index(args.out)


def verify(args):
    from isolation import audit, validate_receipt

    rows = []
    args.out.mkdir(parents=True, exist_ok=True)
    for config_path in sorted((args.run / "primary/tasks").glob("*/task.toml")):
        task = config_path.parent
        out = args.out / task.name
        metadata = tomllib.loads(config_path.read_text())["metadata"]
        meta = metadata["repo2env"]
        source = (
            args.run / "primary/sources" / (metadata["original_source"]["generated_task"] + ".json")
        )
        proof_path = out / "source-isolation.json"
        if out.exists():
            if not (out / "controls.json").exists() or not proof_path.exists():
                raise ValueError(
                    f"Incomplete verification; preserve and choose a new output: {out}"
                )
            control = json.loads((out / "controls.json").read_text())
            if control.get("target_platform") != args.platform:
                raise ValueError(
                    f"Cached verification platform differs from {args.platform}: {out}"
                )
            receipt = validate_receipt(task, out / "controls.json", source, [proof_path])
            if receipt["modules"] != sorted(set(args.module)):
                raise ValueError(
                    f"Cached verification import scope differs from requested modules: {out}"
                )
            rows.append(dict(control, isolation_passed=True))
            continue
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                controls(argparse.Namespace(task=task, out=out, platform=args.platform))
            control = json.loads((out / "controls.json").read_text())
            proof = audit(
                dict(
                    instance_id=task.name,
                    repo=meta["repo"],
                    base_commit=meta["ref"],
                    task_dir=str(task),
                    controls=str(out / "controls.json"),
                    source_snapshot=str(source),
                ),
                args.module,
                proof_path,
            )
            if not proof["passed"]:
                raise ValueError("Strict source isolation failed")
            validate_receipt(task, out / "controls.json", source, [proof_path])
            rows.append(dict(control, isolation_passed=True))
        except Exception as exc:
            rows.append(dict(task_id=task.name, qualified=False, error=str(exc)))
        print(
            json.dumps({k: rows[-1].get(k) for k in ("task_id", "qualified", "error")}), flush=True
        )
        dump(
            args.out / "summary.json", dict(tasks=rows, qualified=sum(r["qualified"] for r in rows))
        )
    summary = dict(tasks=rows, qualified=sum(r["qualified"] for r in rows))
    dump(args.out / "summary.json", summary)
    index(args.out)
    return summary


def portability(args):
    """Only metadata/FROM differs; check identical source/test/report on amd64."""
    import tomli_w

    from original import unchanged_assets

    arm = json.loads(args.arm_image.read_text())
    amd = json.loads(args.amd_image.read_text())
    if (
        arm["repo"] != amd["repo"]
        or arm["ref"] != amd["ref"]
        or arm["dependencies_sha256"] != amd["dependencies_sha256"]
    ):
        raise ValueError("Portability bootstrap inputs differ")
    if arm["platform"] != "linux/arm64" or amd["platform"] != "linux/amd64":
        raise ValueError("Expected arm64 and amd64 images")
    if (args.arm_image.parent / "installed.txt").read_bytes() != (
        args.amd_image.parent / "installed.txt"
    ).read_bytes():
        raise ValueError("Python versions differ between architectures")
    out = args.out.resolve()
    if out.is_relative_to(args.task.resolve()):
        raise ValueError("Output must not be nested inside source task")
    out.mkdir(parents=True, exist_ok=False)
    try:
        task = out / "task" / (args.task.name + "-amd64")
        shutil.copytree(args.task, task)
        p = task / "environment/Dockerfile"
        old = "FROM " + arm["image_tag"] + "\n"
        if p.read_text().count(old) != 1:
            raise ValueError("Unexpected task bootstrap")
        p.write_text(p.read_text().replace(old, "FROM " + amd["image_tag"] + "\n", 1))
        config = tomllib.loads((task / "task.toml").read_text())
        config["task"]["name"] += "-amd64"
        config["metadata"]["portability"] = dict(
            original_task=args.task.name,
            platform="linux/amd64",
            bootstrap_image=amd["image_digest"],
        )
        (task / "task.toml").write_text(tomli_w.dumps(config))
        before = unchanged_assets(args.task)
        after = unchanged_assets(task)
        before.pop("environment/Dockerfile")
        after.pop("environment/Dockerfile")
        if (
            before != after
            or (args.task / "instruction.md").read_bytes() != (task / "instruction.md").read_bytes()
        ):
            raise ValueError("Portability changed task assets")
        dump(
            out / "variant.json",
            dict(
                source_task=str(args.task),
                arm_image=arm,
                amd_image=amd,
                identical_assets=before,
                instruction_sha256=sha(task / "instruction.md"),
                script_sha256=sha(__file__),
            ),
        )
        controls(argparse.Namespace(task=task, out=out / "controls", platform="linux/amd64"))
    finally:
        index(out)


def batch(args):
    """Sequential approved source batches; each candidate keeps native/fresh controls."""
    jobs = json.loads(args.jobs.read_text())["jobs"]
    for job in jobs:
        modules = job.get("modules")
        if (
            not isinstance(modules, list)
            or not modules
            or any(
                not isinstance(m, str) or not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", m)
                for m in modules
            )
        ):
            raise ValueError("Every batch job needs explicit import modules before mining")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    shutil.copy2(args.jobs, out / "jobs.json")
    shutil.copy2(__file__, out / "expansion.py")
    statuses = []
    try:
        for job in jobs:
            started = time.monotonic()
            name = job["name"]
            try:
                image_path = Path(job["image"])
                platform = json.loads(image_path.read_text())["platform"]
                if (
                    platform not in ("linux/amd64", "linux/arm64")
                    or job.get("platform", platform) != platform
                ):
                    raise ValueError("Batch platform must match a supported image receipt platform")
                mine(
                    argparse.Namespace(
                        catalog=Path(job["catalog"]),
                        image=image_path,
                        previous=[Path(p) for p in job.get("previous", [])],
                        limit=job.get("limit", 150),
                        out=out / name,
                    )
                )
                summary = verify(
                    argparse.Namespace(
                        run=out / name, out=args.controls, platform=platform, module=job["modules"]
                    )
                )
                failed = [row["task_id"] for row in summary["tasks"] if not row["qualified"]]
                statuses.append(
                    dict(
                        name=name,
                        completed=not failed,
                        platform=platform,
                        qualified=summary["qualified"],
                        attempted=len(summary["tasks"]),
                        failed_tasks=failed,
                        elapsed_seconds=time.monotonic() - started,
                    )
                )
            except Exception as exc:
                statuses.append(
                    dict(
                        name=name,
                        completed=False,
                        error=str(exc),
                        elapsed_seconds=time.monotonic() - started,
                    )
                )
            dump(out / "status.json", statuses)
        if any(not status["completed"] for status in statuses):
            raise RuntimeError(
                "One or more batch jobs failed; inspect status.json and task receipts"
            )
    finally:
        index(out)


def freeze(args):
    """Validate every proposed member before freezing split or exporting inputs."""
    catalog = json.loads(args.catalog.read_text())
    review_document = json.loads(args.review.read_text())
    reviews = review_document["tasks"]
    lookup = {r["instance_id"]: r for r in catalog["candidates"]}
    accepted = []
    for review in reviews:
        if review["disposition"] != "eligible":
            continue
        row = lookup[review["instance_id"]]
        required = (
            "family",
            "intent",
            "length_bucket",
            "date_stratum",
            "patch_files_bucket",
            "patch_lines_bucket",
            "size_bucket",
        )
        if any(k not in review for k in required) or review["intent"] == "unclassified":
            raise ValueError("Incomplete composition/family review")
        control = json.loads(Path(review["controls"]).read_text())
        task = Path(row["task_dir"])
        if control["task_id"] != row["instance_id"] or not controls_qualify(control["results"]):
            raise ValueError("Controls do not qualify")
        actual = {str(p.relative_to(task)): sha(p) for p in task.rglob("*") if p.is_file()}
        if actual != control["task_hashes"]:
            raise ValueError("Task changed since controls")
        from original import source_text

        snapshot = Path(row["source_snapshot"])
        if (
            sha(snapshot) != row["original_source"]["snapshot_sha256"]
            or source_text(json.loads(snapshot.read_bytes()))[0].encode()
            != (task / "instruction.md").read_bytes()
        ):
            raise ValueError("Original source report changed")
        if row["problem_statement"].encode() != (task / "instruction.md").read_bytes():
            raise ValueError("Candidate report differs from validated original")
        meta = tomllib.loads((task / "task.toml").read_text())["metadata"]["repo2env"]
        if meta["repo"] != row["repo"] or meta["ref"] != row["base_commit"]:
            raise ValueError("Candidate repository/base differs from validated task")
        if row["patch"] != (task / "solution/patch.diff").read_text() or row[
            "repair_fingerprint"
        ] != fingerprint(row["repo"], row["patch"]):
            raise ValueError("Candidate patch/fingerprint differs from validated task")
        from isolation import validate_receipt

        validate_receipt(
            task,
            Path(review["controls"]),
            snapshot,
            [Path(review["controls"]).parent / "source-isolation.json"],
        )
        accepted.append(dict(row, **{k: review[k] for k in required}))
    from selection import split_general

    split = split_general(accepted, args.validation_repos)
    if not accepted:
        raise ValueError("No qualified reviewed tasks to freeze")
    if "environments" not in review_document.get("provenance", {}):
        raise ValueError("Portable environment inventory is required before freezing")
    out = args.out.resolve()
    for review in reviews:
        if review["disposition"] == "eligible" and out.is_relative_to(
            Path(review["controls"]).parent.resolve()
        ):
            raise ValueError("Output must not be nested inside source controls")
    if any(out.is_relative_to(Path(row["task_dir"]).resolve()) for row in accepted):
        raise ValueError("Output must not be nested inside source tasks")
    out.mkdir(parents=True, exist_ok=False)
    try:
        from workflow import append

        by_review = {r["instance_id"]: r for r in reviews}
        images = set()
        partitions = {name: list(split[name]) for name in ("training", "validation")}
        if getattr(args, "include_supplementary", False):
            accepted_ids = {r["instance_id"] for r in accepted}
            partitions["supplementary"] = [
                key for key in split["supplementary"] if key in accepted_ids
            ]
        exported_ids = [key for keys in partitions.values() for key in keys]
        provenance_inputs = review_document.get("provenance", {})
        for name, record in provenance_inputs.items():
            if sha(record["path"]) != record["sha256"]:
                raise ValueError("Provenance input changed since collection")
            destination = out / "provenance" / (name + ".json")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(record["path"], destination)
        for partition, keys in partitions.items():
            for instance_id in keys:
                row = lookup[instance_id]
                append(
                    out / (partition + "-inputs.jsonl"),
                    {
                        k: row[k]
                        for k in ("instance_id", "repo", "base_commit", "problem_statement")
                    },
                )
                shutil.copytree(row["task_dir"], out / "evaluator-tasks" / instance_id)
                provenance = out / "provenance" / instance_id
                provenance.mkdir(parents=True)
                shutil.copy2(row["source_snapshot"], provenance / "source.json")
                shutil.copytree(
                    Path(by_review[instance_id]["controls"]).parent, provenance / "controls"
                )
                dockerfile = (Path(row["task_dir"]) / "environment/Dockerfile").read_text()
                images.add(re.search(r"(?m)^FROM (\S+)", dockerfile)[1])
        dump(
            out / "split.json",
            dict(
                split,
                catalog_sha256=sha(args.catalog),
                review_sha256=sha(args.review),
                script_sha256=sha(__file__),
            ),
        )
        shutil.copy2(args.catalog, out / "catalog.json")
        shutil.copy2(args.review, out / "review.json")
        tooling = out / "provenance/tooling"
        tooling.mkdir(parents=True)
        for source in Path(__file__).parent.iterdir():
            if source.is_file():
                shutil.copy2(source, tooling / source.name)
        shutil.copy2(ROOT / "uv.lock", tooling / "uv.lock")
        if images and getattr(args, "include_images", False):
            command(
                ["docker", "image", "save", "-o", out / "bootstrap-images.tar", *sorted(images)],
                timeout=900,
            )
        dump(
            out / "images.json",
            {
                tag: json.loads(command(["docker", "image", "inspect", tag]).stdout)[0]["Id"]
                for tag in sorted(images)
            },
        )
        if "environments" in provenance_inputs:
            inventory = json.loads(Path(provenance_inputs["environments"]["path"]).read_text())[
                "images"
            ]
            for tag, record in sorted(inventory.items()):
                if (
                    tag in images
                    and json.loads(command(["docker", "image", "inspect", tag]).stdout)[0]["Id"]
                    != record["image_digest"]
                ):
                    raise ValueError("Bootstrap image changed since inventory")
                destination = (
                    out / "provenance/environments" / record["image_digest"].removeprefix("sha256:")
                )
                destination.mkdir(parents=True, exist_ok=True)
                for name, entry in record["files"].items():
                    if sha(entry["path"]) != entry["sha256"]:
                        raise ValueError("Environment recipe changed since inventory")
                    relative = Path(name)
                    if relative.is_absolute() or ".." in relative.parts:
                        raise ValueError("Unsafe portable recipe member")
                    target = destination / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(entry["path"], target)
        from recovery import Bundle

        frozen_bundle = Bundle(out)
        for tag in images:
            frozen_bundle.plan(tag)
        base_images = {}
        for instance_id in exported_ids:
            control = json.loads(Path(by_review[instance_id]["controls"]).read_text())
            tag = "local/repair-task:" + instance_id.lower()
            image_id = json.loads(command(["docker", "image", "inspect", tag]).stdout)[0]["Id"]
            if image_id != control.get("image_id"):
                raise ValueError("Task image changed since controls")
            base_images[instance_id] = dict(
                image_tag=tag,
                image_id=image_id,
                base_commit=lookup[instance_id]["base_commit"],
                controls_sha256=sha(by_review[instance_id]["controls"]),
            )
        if base_images and getattr(args, "include_images", False):
            command(
                [
                    "docker",
                    "image",
                    "save",
                    "-o",
                    out / "base-images.tar",
                    *[base_images[key]["image_tag"] for key in sorted(base_images)],
                ],
                timeout=900,
            )
        dump(out / "base-images.json", base_images)
        task_index = []
        for partition, keys in partitions.items():
            for key in keys:
                row = lookup[key]
                proof = by_review[key]
                image = base_images[key]
                task_index.append(
                    dict(
                        instance_id=key,
                        repo=row["repo"],
                        base_commit=row["base_commit"],
                        task_dir="evaluator-tasks/" + key,
                        source="provenance/" + key + "/source.json",
                        controls="provenance/" + key + "/controls/controls.json",
                        family=proof["family"],
                        intent=proof["intent"],
                        partition=partition,
                        image_id=image["image_id"],
                        image_tag=image["image_tag"],
                        controls_sha256=sha(proof["controls"]),
                    )
                )
        (out / "task-index.jsonl").write_text("".join(json.dumps(row) + "\n" for row in task_index))

        dump(
            out / "complete.json",
            dict(
                export_complete=True,
                created_utc=datetime.now(timezone.utc).isoformat(),
                split_sha256=sha(out / "split.json"),
                actual_size=split["actual_size"],
                exported_tasks=len(exported_ids),
                exported_supplementary=len(partitions.get("supplementary", [])),
                all_qualified_records_exported=True,
            ),
        )
    except BaseException as exc:
        dump(out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise
    finally:
        index(out)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    d = sub.add_parser("discover")
    d.add_argument("--repos", nargs="+", required=True)
    d.add_argument("--limit", type=int, default=50)
    d.add_argument("--after", required=True)
    d.add_argument("--until", required=True)
    d.add_argument("--previous", type=Path, nargs="*", default=[])
    d.add_argument("--out", type=Path, required=True)
    d.set_defaults(func=discover)
    i = sub.add_parser("inspect")
    i.add_argument("--discovery", type=Path, required=True)
    i.add_argument("--sources", type=Path, required=True)
    i.add_argument("--comparison-corpus", type=Path)
    i.add_argument("--out", type=Path, required=True)
    i.set_defaults(func=inspect_discovery)
    m = sub.add_parser("mine")
    m.add_argument("--catalog", type=Path, required=True)
    m.add_argument("--image", type=Path, required=True)
    m.add_argument("--previous", type=Path, nargs="*", default=[])
    m.add_argument("--limit", type=int, default=3)
    m.add_argument("--validation-timeout", type=int, default=180)
    m.add_argument("--out", type=Path, required=True)
    m.set_defaults(func=mine)
    f = sub.add_parser("freeze")
    f.add_argument("--catalog", type=Path, required=True)
    f.add_argument("--review", type=Path, required=True)
    f.add_argument("--validation-repos", nargs="*", default=[])
    f.add_argument("--include-images", action="store_true")
    f.add_argument(
        "--include-supplementary",
        action="store_true",
        help="Also export validated supplementary task assets and images without adding training families",
    )
    f.add_argument("--out", type=Path, required=True)
    f.set_defaults(func=freeze)
    c = sub.add_parser("collect")
    c.add_argument("--inspection", type=Path, required=True)
    c.add_argument("--runs", type=Path, nargs="+", required=True)
    c.add_argument("--controls", type=Path, required=True)
    c.add_argument("--sources", type=Path, required=True)
    c.add_argument("--annotations", type=Path)
    c.add_argument("--run-manifest", type=Path)
    c.add_argument("--environments", type=Path)
    c.add_argument("--comparison-corpus", type=Path)
    c.add_argument("--policy", type=Path, required=True)
    c.add_argument("--out", type=Path, required=True)
    c.set_defaults(func=collect)
    v = sub.add_parser("verify")
    v.add_argument("--run", type=Path, required=True)
    v.add_argument("--module", action="append", required=True)
    v.add_argument("--out", type=Path, required=True)
    v.add_argument("--platform", choices=["linux/arm64", "linux/amd64"], default="linux/amd64")
    v.set_defaults(func=verify)
    po = sub.add_parser("portability")
    po.add_argument("--task", type=Path, required=True)
    po.add_argument("--arm-image", type=Path, required=True)
    po.add_argument("--amd-image", type=Path, required=True)
    po.add_argument("--out", type=Path, required=True)
    po.set_defaults(func=portability)
    b = sub.add_parser("batch")
    b.add_argument("--jobs", type=Path, required=True)
    b.add_argument("--controls", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.set_defaults(func=batch)
    a = p.parse_args()
    if hasattr(a, "limit") and not 1 <= a.limit <= 150:
        p.error("limit must be 1..150")
    if hasattr(a, "size") and a.size <= 0:
        p.error("size must be positive")
    a.func(a)


if __name__ == "__main__":
    main()
