"""Prepare a self-contained Hugging Face dataset from verified mined-task bundles."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tarfile
import tomllib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from workflow import controls_qualify, dump, sha


def safe_member(root, name):
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("Unsafe bundle member: " + name)
    path = (root / str(relative)).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Bundle member escapes root")
    return path


def checked_task(bundle, row):
    task = safe_member(bundle, row["task_dir"])
    if task.parent != (bundle / "evaluator-tasks").resolve() or task.name != row["instance_id"]:
        raise ValueError("Task identity/path differs")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", row["repo"]) or not re.fullmatch(
        r"[a-f0-9]{40}", row["base_commit"]
    ):
        raise ValueError("Unpinned repository/base")
    control_path = safe_member(bundle, row["controls"])
    if row.get("controls_sha256") and sha(control_path) != row["controls_sha256"]:
        raise ValueError("Control receipt hash differs")
    control = json.loads(control_path.read_text())
    if control["task_id"] != row["instance_id"] or not controls_qualify(control["results"]):
        raise ValueError("Functional controls do not qualify")
    actual = {str(p.relative_to(task)): sha(p) for p in task.rglob("*") if p.is_file()}
    if any(p.is_symlink() for p in task.rglob("*")) or actual != control["task_hashes"]:
        raise ValueError("Task assets changed since controls")
    config = tomllib.loads((task / "task.toml").read_text())
    meta = config["metadata"]["repo2env"]
    if (meta["repo"], meta["ref"]) != (row["repo"], row["base_commit"]):
        raise ValueError("Task metadata identity differs")
    source_path = safe_member(bundle, row["source"])
    original = config["metadata"].get("original_source", {})
    if original.get("snapshot_sha256") != sha(source_path):
        raise ValueError("Original source snapshot differs")
    from original import source_text

    report = (task / "instruction.md").read_bytes().decode()
    if source_text(json.loads(source_path.read_text()))[0] != report:
        raise ValueError("Original issue wording differs")
    from isolation import validate_receipt

    provenance = bundle / "provenance" / row["instance_id"]
    isolation = validate_receipt(
        task,
        control_path,
        source_path,
        [provenance / "final-isolation.json", provenance / "controls/source-isolation.json"],
        provenance / "historical-metadata-adjudication.json",
    )
    label = meta[meta["pipeline"]]
    if not label["fail_to_pass"] or not label["pass_to_pass"]:
        raise ValueError("Empty F2P/P2P guard")
    script = (task / "tests/test.sh").read_text()
    match = re.search(
        r"git apply[^\n]*<<['\"]?([A-Za-z0-9_]+)['\"]?\n(.*?)\n\1(?:\n|$)", script, re.S
    )
    record = dict(
        instance_id=row["instance_id"],
        repo=row["repo"],
        base_commit=row["base_commit"],
        problem_statement=report,
        patch=(task / "solution/patch.diff").read_text(),
        test_patch=match[2] + "\n" if match else None,
        verifier_script=script,
        fail_to_pass=label["fail_to_pass"],
        pass_to_pass=label["pass_to_pass"],
        source_url=meta["reference"],
        family_id=row.get("family", row["instance_id"]),
        intent=row.get("intent", "unclassified"),
        historical_partition=row.get("partition"),
        task_path=row["task_dir"],
        historical_image_id=control.get("image_id"),
        qualification="historical native controls: unchanged fails, reference passes twice",
        isolation_status=isolation["status"],
        isolation_receipt_sha256=isolation["receipt_sha256"],
        portability="original Linux ARM64; full-collection AMD64 recovery not established",
    )
    qualification_path = provenance / "qualification.json"
    if (
        bool(row.get("qualification_sha256") or row.get("qualification"))
        != qualification_path.exists()
    ):
        raise ValueError("Indexed qualification receipt is missing or unindexed")
    if qualification_path.exists():
        if row.get("qualification_sha256") != sha(qualification_path):
            raise ValueError("Packaged qualification receipt hash differs")
        qualification = json.loads(qualification_path.read_text())
        scan_path = provenance / "source-copy-scan.json"
        if (
            qualification.get("platform") != "linux/amd64"
            or control.get("target_platform") != qualification["platform"]
            or qualification.get("image_id") != control["image_id"]
            or qualification.get("controls_sha256") != sha(control_path)
            or qualification.get("source_isolation_sha256") != isolation["receipt_sha256"]
            or not scan_path.exists()
            or qualification.get("source_copy_scan_sha256") != sha(scan_path)
            or qualification.get("bootstrap_versions_match") is not True
            or qualification.get("source_copy_hygiene") is not True
        ):
            raise ValueError("Packaged AMD64 qualification evidence differs")
        scan = json.loads(scan_path.read_text())
        if (
            scan.get("image_id") != control["image_id"]
            or scan.get("passed") is not True
            or scan.get("remaining_copies")
            or (scan.get("copies") and "remaining_copies" not in scan)
        ):
            raise ValueError("Packaged source-copy hygiene is not established")
        audit_path = bundle / "source-copy-audit.json"
        if bool(qualification.get("enhanced_source_copy_audit_sha256")) != audit_path.exists():
            raise ValueError("Enhanced source-copy audit is missing or unindexed")
        if audit_path.exists():
            if sha(audit_path) != qualification["enhanced_source_copy_audit_sha256"]:
                raise ValueError("Enhanced source-copy audit hash differs")
            audit = json.loads(audit_path.read_text())
            audited = [item for item in audit["records"] if item["task_id"] == row["instance_id"]]
            modules = isolation["modules"]
            if (
                len(audited) != 1
                or audited[0].get("passed") is not True
                or audited[0].get("copies")
                or audited[0].get("error")
                or audited[0].get("image_id") != control["image_id"]
                or audited[0].get("modules") != modules
                or audited[0].get("packages") != sorted({name.split(".")[0] for name in modules})
            ):
                raise ValueError("Enhanced source-copy audit image/module/scope binding differs")
        settings_path = bundle / "qualification-settings.json"
        if bool(qualification.get("qualification_settings_sha256")) != settings_path.exists():
            raise ValueError("Qualification settings are missing or unindexed")
        if settings_path.exists():
            if sha(settings_path) != qualification["qualification_settings_sha256"]:
                raise ValueError("Qualification settings hash differs")
            settings = json.loads(settings_path.read_text())
            limits = [item for item in settings["records"] if item["task_id"] == row["instance_id"]]
            if (
                len(limits) != 1
                or limits[0].get("source_isolation_sha256") != isolation["receipt_sha256"]
            ):
                raise ValueError("Qualification settings proof identity differs")
            for name in ["isolation_timeout_seconds", "recovery_isolation_timeout_seconds"]:
                if (
                    type(qualification.get(name)) is not int
                    or qualification[name] <= 0
                    or qualification[name] != limits[0].get(name)
                ):
                    raise ValueError("Qualification isolation limits differ")
            record["qualification_limits"] = dict(
                test_timeout_seconds=qualification["test_timeout_seconds"],
                observed_isolation_timeout_seconds=qualification["isolation_timeout_seconds"],
                recovery_isolation_timeout_seconds=qualification[
                    "recovery_isolation_timeout_seconds"
                ],
            )
        record.update(
            qualification="Fresh Linux AMD64 unchanged/reference/repeated-reference controls, strict isolation and source-copy hygiene",
            tested_platform="linux/amd64",
            tested_image_id=control["image_id"],
            qualification_receipt_sha256=sha(qualification_path),
            portability="Linux AMD64 tested under ARM64 host emulation; native AMD64-host coverage is separate",
        )
    return task, source_path, control_path, record


def write_licensing(out, records, notices):
    """Explain the tooling/data boundary and retain source evidence, not new grants."""
    out = Path(out)
    (out / "LICENSES").mkdir()
    (out / "LICENSE").write_text("""Python Repair Tasks — dataset licensing

Task content, including problem statements, source patches, test patches and
source snapshots, is derived from upstream repositories and remains subject to
its applicable upstream licenses and copyright notices. No single replacement
license or additional non-commercial restriction is imposed on that content.

The companion replication/evaluation tooling is Apache-2.0. That license does
not relicense third-party task content. The Apache license text is provided in
LICENSES/Apache-2.0.txt for the tooling and embedded upstream PR-runtime verifier.

See THIRD_PARTY_NOTICES.md and source-notices.json for provenance and retained
notice evidence. A repository license label does not override file-level terms
or establish permissions for content whose licensing is unresolved.
""")
    (out / "THIRD_PARTY_NOTICES.md").write_text("""# Third-party notices

The replication/evaluation tooling is released under Apache-2.0. Task content
(problem statements, patches and tests) retains its applicable upstream terms.
This separates tooling from task content, following the presentation used by
[SWE-bench Pro](https://huggingface.co/datasets/ScaleAI/SWE-bench_Pro#license).

## Task sources

`source-notices.json` maps each task to its repository, pinned base, source URL
and available exact-commit notice copies under `licenses/` in the assets archive.
Original notices are retained verbatim. Detected labels are descriptive evidence,
not a replacement license, an AND/OR interpretation or a permission guarantee.
File-level and third-party terms, including applicable copyleft conditions,
remain in effect. The per-task component manifest records the report contribution-license basis
and scoped notice provenance when reviewed. For exports without that review,
complete the companion licensing checks before release.

## Upstream verifier and dependency

Tasks embed the PR-runtime verifier from Hugging Face Repo2RLEnv 0.9.5,
commit `9d8b155766d85f73da6a0c467aec104c821ac49a`, whose original implementation
is Apache-2.0. Its license text is included in `LICENSES/Apache-2.0.txt`.
Source: https://github.com/huggingface/Repo2RLEnv/tree/9d8b155766d85f73da6a0c467aec104c821ac49a

The separately installed Repo2RLEnv package declares Apache-2.0 AND MIT because
it also distributes adapted third-party recipes. Its own third-party notices
apply to that package; this statement does not apply those recipe terms to all
task data. See:
https://github.com/huggingface/Repo2RLEnv/blob/9d8b155766d85f73da6a0c467aec104c821ac49a/THIRD_PARTY_NOTICES.md
""")
    shutil.copy2(Path(__file__).resolve().parents[2] / "LICENSE", out / "LICENSES/Apache-2.0.txt")
    dump(
        out / "source-notices.json",
        dict(
            schema_version=1,
            policy="Task content retains applicable upstream terms; tooling Apache-2.0 does not relicense it.",
            evidence_scope=(
                "Pinned notices, affected-file headers and documented supplemental notice provenance; component terms and report contribution-license basis retained per task."
                if all(record.get("license_components") for record in records)
                else "Pinned repository notices; component-specific terms and original-report permissions require separate review."
            ),
            tasks={
                record["instance_id"]: dict(
                    repo=record["repo"],
                    base_commit=record["base_commit"],
                    source_url=record["source_url"],
                    detected_repository_license=record["source_license"],
                    notices=notices[record["instance_id"]],
                    components=record.get("license_components"),
                )
                for record in records
            },
        ),
    )
    return {
        name: out / name
        for name in (
            "LICENSE",
            "THIRD_PARTY_NOTICES.md",
            "source-notices.json",
            "LICENSES/Apache-2.0.txt",
        )
    }


def export(bundle, out, task_ids=None, licenses=None, exclusions=None):
    bundle, out = Path(bundle).resolve(), Path(out).resolve()
    if out.exists():
        raise ValueError("Use a new immutable output directory")
    complete = json.loads((bundle / "complete.json").read_text())
    if not complete.get("export_complete"):
        raise ValueError("Source bundle is incomplete")
    rows = [
        json.loads(line)
        for line in (bundle / "task-index.jsonl").read_text().splitlines()
        if line.strip()
    ]
    ids = [row["instance_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate task ID")
    if task_ids is not None:
        if set(task_ids) - set(ids):
            raise ValueError("Requested task ID absent from frozen bundle")
        rows = [r for r in rows if r["instance_id"] in set(task_ids)]
    exclusions = exclusions or {}
    excluded = exclusions.get("tasks", {})
    if not isinstance(excluded, dict) or any(
        not isinstance(reason, str) or not reason.strip() for reason in excluded.values()
    ):
        raise ValueError("Exclusions require a task-ID mapping with nonempty reasons")
    missing_exclusions = set(excluded) - set(ids)
    if missing_exclusions:
        applied_path = bundle / "release-exclusions.json"
        already_applied = set(complete.get("exclusions_applied", []))
        if (
            not applied_path.exists()
            or json.loads(applied_path.read_text()) != exclusions
            or not missing_exclusions <= already_applied
        ):
            raise ValueError("Excluded task ID absent from frozen bundle")
    rows = [row for row in rows if row["instance_id"] not in excluded]
    if not rows:
        raise ValueError("No tasks selected")
    licenses = licenses or {}
    out.mkdir(parents=True)
    members = {}
    records = []
    notices = {}
    review_path = bundle / "quality-review.json"
    reviews = (
        {row["task_id"]: row for row in json.loads(review_path.read_text())["records"]}
        if review_path.exists()
        else {}
    )
    try:
        for row in sorted(rows, key=lambda r: r["instance_id"]):
            task, source, control, record = checked_task(bundle, row)
            if (
                exclusions.get("require_strict_isolation")
                and record["isolation_status"] != "strict_pass"
            ):
                raise ValueError("Release policy requires strict isolation: " + row["instance_id"])
            licensing = licenses.get(
                row["instance_id"],
                licenses.get(row["repo"] + "@" + row["base_commit"], licenses.get(row["repo"], {})),
            )
            record["source_license"] = licensing.get("spdx_id", "NOASSERTION")
            record["source_license_urls"] = [r["url"] for r in licensing.get("files", [])]
            if licensing.get("components"):
                record["license_components"] = licensing["components"]
            if review_path.exists():
                review = reviews.get(row["instance_id"])
                record["statement_review"] = (
                    dict(status=review["verdict"], notes=review["reason"])
                    if review
                    else dict(
                        status="not_manually_reviewed",
                        notes="Execution-qualified; outside the disclosed semantic-review sample.",
                    )
                )
            notices[row["instance_id"]] = [
                {k: notice[k] for k in ("source_path", "url", "sha256")}
                | {
                    "archive_member": "licenses/" + notice["sha256"] + ".txt",
                    "evidence_role": notice.get("evidence_role", "exact-base notice"),
                }
                for notice in licensing.get("files", [])
            ]
            for notice in licensing.get("files", []):
                p = Path(notice["notice_path"])
                if sha(p) != notice["sha256"]:
                    raise ValueError("Source license notice hash differs")
                members["licenses/" + notice["sha256"] + ".txt"] = p
            records.append(record)
            for p in task.rglob("*"):
                if p.is_file():
                    members[str(p.relative_to(bundle))] = p
            for p in (source, control):
                members[str(p.relative_to(bundle))] = p
            for name in [
                "final-isolation.json",
                "controls/source-isolation.json",
                "historical-metadata-adjudication.json",
                "qualification.json",
                "source-copy-scan.json",
                "controls/nop/reward-details.json",
                "controls/oracle/reward-details.json",
                "controls/oracle-repeat/reward-details.json",
            ]:
                p = bundle / "provenance" / row["instance_id"] / name
                if p.exists():
                    members[str(p.relative_to(bundle))] = p
        members.update(write_licensing(out, records, notices))
        license_texts = []
        for item in licenses.get("__standard_license_texts__", []):
            name = item["name"]
            if not re.fullmatch(r"[A-Za-z0-9.-]+", name):
                raise ValueError("Unsafe license text name")
            source = Path(item["path"])
            if sha(source) != item["sha256"]:
                raise ValueError("Standard license text hash differs")
            member = "LICENSES/" + ("SPDX-Apache-2.0" if name == "Apache-2.0" else name) + ".txt"
            target = out / member
            shutil.copy2(source, target)
            members[member] = target
            license_texts.append(
                dict(name=name, source_url=item["url"], archive_member=member, sha256=sha(target))
            )
        if license_texts:
            dump(
                out / "license-texts.json",
                dict(
                    role="Standard license texts supplement, and do not replace, exact-source copyright and component notices.",
                    licenses=license_texts,
                ),
            )
            members["license-texts.json"] = out / "license-texts.json"
        for name in [
            "qualification.json",
            "quality-review.json",
            "source-copy-audit.json",
            "qualification-settings.json",
        ]:
            if (bundle / name).exists():
                members[name] = bundle / name
        if exclusions:
            dump(out / "release-exclusions.json", exclusions)
            members["release-exclusions.json"] = out / "release-exclusions.json"
        # Recovery recipes are small and shared. Model weights, image TARs, private
        # competition material and full historical logs are outside this allowlist.
        environment_inventory = bundle / "provenance/environments.json"
        from recovery import Bundle

        portable = Bundle(bundle)
        for tag in portable.environments:
            portable.plan(tag)
        members["provenance/environments.json"] = environment_inventory
        for p in (bundle / "provenance/environments").rglob("*"):
            if p.is_file():
                if p.is_symlink():
                    raise ValueError("Symlink in portable recipes")
                members[str(p.relative_to(bundle))] = p
        out.joinpath("data").mkdir()
        with (
            (out / "data/tasks.jsonl").open("w") as full,
            (out / "data/agent-inputs.jsonl").open("w") as inputs,
        ):
            for record in records:
                full.write(json.dumps(record) + "\n")
                inputs.write(
                    json.dumps(
                        {
                            k: record[k]
                            for k in ("instance_id", "repo", "base_commit", "problem_statement")
                        }
                    )
                    + "\n"
                )
        checksums = {
            name: dict(bytes=p.stat().st_size, sha256=sha(p)) for name, p in sorted(members.items())
        }
        with tarfile.open(out / "task-assets.tar.gz", "w:gz") as archive:
            for name, p in sorted(members.items()):
                archive.add(p, arcname=name, recursive=False)
            # Keep the existing recovery interface directly usable after unpacking.
            for name, data in [
                ("task-index.jsonl", "".join(json.dumps(r) + "\n" for r in rows).encode()),
                ("release-member-hashes.json", json.dumps(checksums, indent=2).encode()),
            ]:
                import io

                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        dump(
            out / "manifest.json",
            dict(
                schema_version=2,
                created_utc=datetime.now(timezone.utc).isoformat(),
                licensing_policy="Upstream task licenses; separate Apache-2.0 tooling",
                notice_index="source-notices.json",
                tasks=len(records),
                repositories=dict(Counter(r["repo"] for r in records)),
                release_exclusions=excluded,
                require_strict_isolation=bool(exclusions.get("require_strict_isolation")),
                source_index_sha256=sha(bundle / "task-index.jsonl"),
                members=checksums,
                archive_sha256=sha(out / "task-assets.tar.gz"),
                excluded=[
                    "Docker image weights/TARs",
                    "full historical logs",
                    "rejected tasks",
                    "competition-provided tasks and labels",
                ],
                unresolved_license_repositories=sorted(
                    {r["repo"] for r in records if not r["source_license_urls"]}
                ),
                inherited_selection_bias="Existing collection was mined with competition-era filters. General defaults apply to new mining and cannot restore tasks never collected.",
                qualification=(
                    "Packaged fresh AMD64 controls, strict source isolation and source-copy hygiene; no agent solve claim."
                    if (bundle / "qualification.json").exists()
                    else "Historical evidence verified by hashes; no fresh all-task execution or agent solve claim."
                ),
            ),
        )
        from dataset_stats import summarize

        card_stats = summarize(out)
        card_stats["statement_review_counts"] = dict(
            Counter(
                record.get("statement_review", {}).get("status", "not_manually_reviewed")
                for record in records
            )
        )
        allowance_count = 0
        for record in records:
            provenance = bundle / "provenance" / record["instance_id"]
            proof = next(
                path
                for path in [
                    provenance / "final-isolation.json",
                    provenance / "controls/source-isolation.json",
                ]
                if path.exists()
            )
            allowance_count += bool(
                json.loads(proof.read_text()).get("observed", {}).get("fsck_metadata_exceptions")
            )
        (out / "README.md").write_text(
            card(
                len(records),
                qualified=(bundle / "qualification.json").exists(),
                stats=card_stats,
                review=json.loads(review_path.read_text()) if review_path.exists() else None,
                isolation_allowances=allowance_count,
            )
        )
        dump(
            out / "checksums.json",
            {str(p.relative_to(out)): sha(p) for p in out.rglob("*") if p.is_file()},
        )
        return dict(
            tasks=len(records),
            archive_bytes=(out / "task-assets.tar.gz").stat().st_size,
            repositories=len({r["repo"] for r in records}),
            out=str(out),
        )
    except BaseException as exc:
        dump(out / "failure.json", dict(type=type(exc).__name__, message=str(exc)))
        raise


def card(count, qualified=False, *, stats=None, review=None, isolation_allowances=None):
    """Render the card from the exported records and retained review evidence."""
    upstream = "https://github.com/huggingface/Repo2RLEnv"
    pinned = upstream + "/tree/9d8b155766d85f73da6a0c467aec104c821ac49a"
    runtime = (
        upstream
        + "/blob/9d8b155766d85f73da6a0c467aec104c821ac49a/src/repo2rlenv/pipelines/pr_runtime.py"
    )
    code = "https://github.com/aismlv/python-repair-tasks"
    hub = "https://huggingface.co/datasets/aismlv/python-repair-tasks"
    statistics_text = ""
    if stats:
        if stats["tasks"] != count or sum(stats["repositories_by_task_count"].values()) != count:
            raise ValueError("Card statistics differ from the exported task count")
        statistics_text = f"""## Dataset at a glance

| Measure | Value |
| --- | ---: |
| Tasks | {count:,} |
| Source repositories | {stats["repositories"]:,} |
| Repair families | {stats["unique_repair_families"]:,} |
| Variants beyond one task per family | {stats["extra_variants_beyond_one_per_family"]:,} |
| Pinned repository/base pairs | {stats["unique_repository_base_pairs"]:,} |
| Median source patch | {stats["source_patch_files"]["median"]:g} files; {stats["source_changed_lines"]["median"]:g} changed lines |
| 90th-percentile source patch | {stats["source_patch_files"]["p90"]:g} files; {stats["source_changed_lines"]["p90"]:g} changed lines |
| Median report length | {stats["report_characters"]["median"]:g} characters |
| Required fail-to-pass test occurrences | {stats["fail_to_pass_tests"]["total"]:,} |
| Regression test occurrences | {stats["pass_to_pass_tests"]["total"]:,} |

"""
        dates = stats["merge_dates"]
        if dates["known"]:
            statistics_text += f"Source merge dates: **{dates['earliest']}–{dates['latest']}** ({dates['known']:,} dated tasks).\n\n"
        statistics_text += "Test totals count task–test occurrences, not unique tests. Related variants are correlated.\n\n"
        statistics_text += "### Source repositories\n\n| Repository | Tasks |\n| --- | ---: |\n"
        for repo, n in sorted(
            stats["repositories_by_task_count"].items(), key=lambda item: (-item[1], item[0])
        ):
            statistics_text += f"| [{repo}](https://github.com/{repo}) | {n:,} |\n"
        statistics_text += "\n### Task types\n\nIntent annotations describe the source changes.\n\n| Intent | Tasks | Share |\n| --- | ---: | ---: |\n"
        for intent, n in sorted(stats["intents"].items(), key=lambda item: (-item[1], item[0])):
            label = intent.replace("_", " ").capitalize()
            statistics_text += f"| {label} | {n:,} | {100 * n / count:.1f}% |\n"
        statistics_text += "\n"
    qualification_text = (
        """Every released task passes these checks on its recorded Linux AMD64 image:

| Check | Required result |
| --- | --- |
| Unchanged checkout | At least one required test fails; declared regression guards pass. |
| Reference patch | All required and regression tests pass, in two fresh runs. |
| Dependencies | Rebuilt bootstrap versions match the recorded inventory. |
| Source isolation | Clean pinned base, expected imports, known PR fix objects and evaluator labels absent. |
| Library-copy scan | No target-library runtime copy detected outside the intended checkout. |
| Integrity | Task files, image identities and verification receipts are hash-bound. |

The sweep ran under **AMD64 emulation on an ARM64 Mac**; native AMD64-host execution
has not been verified. Rebuilding requires fresh checks and may produce different
image bytes. The archive includes tested shared recipes, per-task cleanup and
`qualification.json`, `source-copy-audit.json` and `qualification-settings.json`.
Observed audit limits and recommended recovery limits are recorded separately.
"""
        if qualified
        else """Frozen historical controls and task hashes are included: required tests fail
unchanged and pass with the reference twice, with healthy regression guards.
These are historical results; rebuilding requires fresh controls, import/history
isolation and library-copy checks on the recipe's recorded architecture.
"""
    )
    if qualified and isolation_allowances:
        qualification_text += f"\nThe isolation policy permits four known Werkzeug ancestor author-format errors;\n**{isolation_allowances:,} tasks** use this allowance with retained raw diagnostics and ancestry proofs.\n"
    review_text = ""
    if review and stats:
        unreviewed = stats.get("statement_review_counts", {}).get("not_manually_reviewed", count)
        reviewed = count - unreviewed
        review_text = f"- **Semantic review is partial:** {reviewed:,} of {count:,} released tasks were manually reviewed; {unreviewed:,} were outside that sample. "
        if review.get("manually_reviewed") is not None:
            review_text += f"The {review['manually_reviewed']}-task source sample led to {review['excluded_on_review']} exclusions. "
        review_text += (
            "Retained caveats and reasons are in `quality-review.json` inside the archive.\n"
        )
    return f"""---
language:
- en
license: other
license_name: mixed-upstream-licenses
license_link: LICENSE
task_categories:
- text-generation
tags:
- code
- python
- software-engineering
configs:
- config_name: full
  default: true
  data_files:
  - split: train
    path: data/tasks.jsonl
- config_name: agent_inputs
  data_files:
  - split: train
    path: data/agent-inputs.jsonl
---

# Python Repair Tasks

**{count:,} executable Python change tasks mined with [Repo2RLEnv]({upstream})**
for training and evaluating coding agents.
Each task pairs an original public PR report and pinned base commit with a reference
patch, targeted tests and Docker build recipes.

[Replication code and instructions]({code})

## Use the dataset

| Configuration | Contents | Intended use |
| --- | --- | --- |
| `agent_inputs` | Task ID, repository, base commit and original report | Agent prompts, alongside a clean base checkout |
| `full` (default) | Inputs plus reference/test patches, verifier, test IDs, family/intent labels, licenses and evidence | Training data and evaluator setup |

```python
from datasets import load_dataset

dataset_id = "aismlv/python-repair-tasks"
inputs = load_dataset(dataset_id, "agent_inputs", split="train", revision="v0.1.2")
full = load_dataset(dataset_id, "full", split="train", revision="v0.1.2")
```

`full` is the default configuration; its name can be omitted. Both views contain
all {count:,} tasks in a single `train` split. Version **v0.1.2** is public;
no HF account or token is required to load it.
During evaluation, give agents only the input view and clean checkout. Keep
reference patches, hidden tests and verifier assets in the evaluator.

### Reproduce and grade

Download and verify [task-assets.tar.gz]({hub}/resolve/main/task-assets.tar.gz?download=true)
using [checksums.json]({hub}/blob/main/checksums.json). The archive contains:

- Native task directories: instructions, metadata, Dockerfile, reference patch and test runner.
- Shared bootstrap recipes and dependency inventories; no prebuilt images or complete source checkouts.
- Original source snapshots, controls, isolation proofs, review notes and license notices.

In the [replication repository]({code}), use `recovery.py plan` to inspect recipes,
`recovery.py recover` to rebuild and requalify a task, and `workflow.py evaluate`
to grade a candidate patch. See the [usage guide]({code}#rebuild-and-evaluate-a-task).
Builds may need network; grading runs in fresh offline Docker containers without
host mounts. Task code executes inside Docker.

{statistics_text}## Selection criteria

This collection grew out of our work on Kaggle’s
[Google – The Gemma 4 Developer Agent Competition](https://www.kaggle.com/competitions/gemma-4-developer-agent).
We independently mined tasks from public GitHub pull requests, then requalified
them for general Python-agent training and evaluation.

- **Source scope:** merged PRs from selected public repositories, explicit date windows and bounded per-repository retrieval. This is not an exhaustive or random sample of Python development.
- **Change scope:** require nonempty source and test patches; limit source changes to 50 files. Heuristics exclude backports, cherry-picks, reverts, release/version chores, branch syncs and CI-only source changes. Identical normalized source edits are deduplicated within a repository.
- **Historical choices:** the original collection screened for synchronous edits. Earlier training subsets used repository caps and date, intent and report-length targets; this release also retains supplementary family variants, so those subset quotas do not describe the full collection.
- **Execution gates:** require a failing unchanged baseline, healthy regression guards and two passing reference controls, plus dependency, source-isolation and external library-copy checks on the recorded AMD64 environment.
- **Release review:** exclude confirmed statement/reference/test mismatches and tasks failing the release isolation policy. Manual semantic review covers only the disclosed sample below.

These criteria favor changes covered by reproducible targeted tests. Original PR
wording is preserved and may contain solution hints. New mining permits valid
async changes and has no competition sampling caps; it cannot restore previously
skipped tasks.

## Mining and checks

The collection uses [Repo2RLEnv's test-based PR runtime]({runtime}),
with additional controls, source-copy checks and release review in the replication code:

1. **Discover and inspect:** select merged PRs from public repositories within explicit dates. Require source and test changes; exclude backports, reverts, release/version chores and CI-only changes; cap source patches at 50 files and deduplicate identical normalized edits.
2. **Mine tests:** preserve the original PR title/body and identify tests that fail at the pinned base but pass with the source patch.
3. **Verify execution:** run unchanged, reference and repeated-reference controls in fresh containers; check dependencies, Git history, imports and external library copies.
4. **Review and freeze:** record repair families and intent, exclude confirmed quality failures, and package exact files and evidence with hashes.

### Execution evidence

{qualification_text}
## Limits and review coverage

{review_text}- **Targeted tests:** passing the declared tests does not establish exhaustive correctness or an agent solve rate.
- **Original reports:** PR text can include implementation hints and can remain ambiguous. Public source exposure makes this unsuitable as a pristine held-out benchmark.
- **Splits:** `train` contains the complete collection. No validation/test split is supplied; keep whole repositories and repair families together when creating one.

[Release exclusions]({hub}/blob/main/release-exclusions.json) list the omitted task IDs and reasons;
their task-specific records, assets and notices are absent.

## Licenses and references

Task content retains its **applicable upstream component licenses**. Replication
code is Apache-2.0; that tooling license does not relicense reports, patches or tests.
See [LICENSE]({hub}/blob/main/LICENSE),
[source-notices.json]({hub}/blob/main/source-notices.json) and
[license-texts.json]({hub}/blob/main/license-texts.json) for component terms and retained notices.
Per-record `source_license` is a descriptive detector label; use `license_components`
and the file-level notices to assess scope. This is not a blanket grant for downstream models.

- [Repo2RLEnv project]({upstream}) — upstream task generation and runtime verifier.
- [Exact generator revision]({pinned}) — Repo2RLEnv 0.9.5 used for this collection.
- [`pr_runtime` pipeline]({runtime}) — pinned task-generation implementation.
- [Repo2RLEnv documentation](https://huggingface.github.io/Repo2RLEnv/) — current project guide; APIs may differ from the pinned version.
- [Python Repair Tasks replication code]({code}) — mining, recovery, grading and validation records.
"""


def release_files(folder):
    """Only exact checksummed regular files may enter an upload."""
    folder = Path(folder)
    checksums = json.loads((folder / "checksums.json").read_text())
    if not isinstance(checksums, dict) or "checksums.json" in checksums:
        raise ValueError("Invalid release checksum inventory")
    for name, digest in checksums.items():
        if (
            not isinstance(name, str)
            or str(PurePosixPath(name)) != name
            or "\\" in name
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
        ):
            raise ValueError("Invalid release checksum entry")
        safe_member(folder, name)
    expected = set(checksums) | {"checksums.json"}
    paths = list(folder.rglob("*"))
    if any(p.is_symlink() for p in paths):
        raise ValueError("Symlink in release candidate")
    actual = {str(p.relative_to(folder)) for p in paths if p.is_file()}
    if actual != expected:
        raise ValueError("Release file inventory differs from checksums")
    return sorted(expected)


def verify(folder):
    folder = Path(folder)
    release_files(folder)
    checksums = json.loads((folder / "checksums.json").read_text())
    for name, expected in checksums.items():
        if sha(safe_member(folder, name)) != expected:
            raise ValueError("Release checksum differs: " + name)
    manifest = json.loads((folder / "manifest.json").read_text())
    if sha(folder / "task-assets.tar.gz") != manifest["archive_sha256"]:
        raise ValueError("Archive hash differs from manifest")
    with tarfile.open(folder / "task-assets.tar.gz") as archive:
        names = set()
        expected_names = set(manifest["members"]) | {
            "task-index.jsonl",
            "release-member-hashes.json",
        }
        for item in archive:
            if str(PurePosixPath(item.name)) != item.name:
                raise ValueError("Noncanonical archive member")
            safe_member(folder, item.name)
            if not item.isfile() or item.name in names or item.name not in expected_names:
                raise ValueError("Unsafe, duplicate or unlisted archive member")
            names.add(item.name)
            expected = manifest["members"].get(item.name)
            if expected and (
                item.size != expected["bytes"]
                or hashlib.file_digest(archive.extractfile(item), "sha256").hexdigest()
                != expected["sha256"]
            ):
                raise ValueError("Archive member hash or size differs")
        if expected_names != names:
            raise ValueError("Missing archive member")
        if json.load(archive.extractfile("release-member-hashes.json")) != manifest["members"]:
            raise ValueError("Archive member inventory differs from manifest")
    return dict(tasks=manifest["tasks"], files=len(checksums), members=len(names), verified=True)


def _publication_state(path, record):
    import os
    import uuid

    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    with temporary.open("x") as stream:
        stream.write(json.dumps(record, indent=2) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def verify_remote(folder, repo_id, revision, *, private=False):
    from huggingface_hub import HfApi, hf_hub_download

    folder = Path(folder)
    verify(folder)
    api = HfApi()
    info = api.repo_info(repo_id=repo_id, repo_type="dataset", revision=revision)
    if info.private != private:
        raise ValueError("Destination visibility differs; visibility will not be changed")
    if info.sha != revision:
        raise ValueError("Remote revision identity differs")
    expected = json.loads((folder / "checksums.json").read_text())
    expected["checksums.json"] = sha(folder / "checksums.json")
    actual = set(api.list_repo_files(repo_id=repo_id, repo_type="dataset", revision=revision))
    if actual - {".gitattributes"} != set(expected):
        raise ValueError("Remote file inventory differs from verified release")
    for filename, digest in expected.items():
        downloaded = hf_hub_download(repo_id, filename, repo_type="dataset", revision=revision)
        if sha(downloaded) != digest:
            raise ValueError("Remote download hash differs: " + filename)
    return dict(
        repo_id=repo_id,
        revision=revision,
        public=not private,
        private=private,
        download_verified=True,
        files=len(expected),
        remote_inventory_verified=True,
        dataset_url="https://huggingface.co/datasets/" + repo_id,
        revision_url="https://huggingface.co/datasets/" + repo_id + "/tree/" + revision,
    )


def publish(folder, repo_id, public=False, resume=False, *, private=False):
    """Create only the requested visibility and resume an identical release."""
    folder = Path(folder).resolve()
    verify(folder)
    if bool(public) == bool(private):
        raise ValueError("Publication requires exactly one explicit --public or --private")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo_id):
        raise ValueError("Expected explicit namespace/dataset repo ID")
    from huggingface_hub import HfApi
    from huggingface_hub.errors import RepositoryNotFoundError

    api = HfApi()
    pending = folder.parent / (folder.name + "-hub-pending.json")
    identity = dict(
        repo_id=repo_id,
        manifest_sha256=sha(folder / "manifest.json"),
        checksums_sha256=sha(folder / "checksums.json"),
        visibility="private" if private else "public",
    )
    if pending.exists():
        if not resume:
            raise ValueError("Publication state exists; inspect it and use explicit --resume")
        state = json.loads(pending.read_text())
        # Earlier versions supported public destinations only.
        if state.get("visibility") is None and public:
            state["visibility"] = "public"
        if any(state.get(k) != v for k, v in identity.items()):
            raise ValueError("Pending publication belongs to another release or visibility")
    else:
        if resume:
            raise ValueError("No pending publication to resume")
        state = dict(identity, state="planned")
        _publication_state(pending, state)
    try:
        info = api.repo_info(repo_id=repo_id, repo_type="dataset")
    except RepositoryNotFoundError:
        info = None
    if info is not None and info.private != private:
        raise ValueError("Destination visibility differs; visibility will not be changed")
    if info is None:
        if state["state"] not in ("planned", "creating"):
            raise ValueError("Previously created destination is missing")
        state = dict(state, state="creating")
        _publication_state(pending, state)
        created = api.create_repo(
            repo_id=repo_id, repo_type="dataset", private=private, exist_ok=False
        )
        # Persist a successful create response before any following network call.
        state = dict(state, state="created_unbound", created_url=str(created))
        _publication_state(pending, state)
        info = api.repo_info(repo_id=repo_id, repo_type="dataset")
        if info.private != private:
            raise ValueError("Destination visibility differs; visibility will not be changed")
    elif state["state"] in ("planned", "creating"):
        raise ValueError(
            "Existing destination has no bound creation receipt; inspect the destination and pending state. It will not be adopted or overwritten"
        )
    if state["state"] == "created_unbound":
        files = set(api.list_repo_files(repo_id=repo_id, repo_type="dataset", revision=info.sha))
        if files - {".gitattributes"}:
            raise ValueError(
                "New destination changed before initial revision was bound; it will not be overwritten"
            )
        state = dict(state, state="created", initial_revision=info.sha)
        _publication_state(pending, state)
    revision = state.get("revision")
    if revision is None:
        if info.sha != state.get("initial_revision"):
            # Lost upload response: accept only the complete exact release.
            result = verify_remote(folder, repo_id, info.sha, private=private)
            revision = info.sha
        else:
            commit = api.upload_folder(
                repo_id=repo_id,
                repo_type="dataset",
                folder_path=str(folder),
                allow_patterns=release_files(folder),
                parent_commit=state["initial_revision"],
                commit_message="Upload verified Python repair tasks and portable environments",
            )
            revision = commit.oid
        state = dict(state, state="uploaded", revision=revision)
        _publication_state(pending, state)
    result = verify_remote(folder, repo_id, revision, private=private)
    _publication_state(folder.parent / (folder.name + "-hub-receipt.json"), result)
    _publication_state(pending, dict(state, state="download_verified"))
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    e = sub.add_parser("export")
    e.add_argument("--bundle", type=Path, required=True)
    e.add_argument("--out", type=Path, required=True)
    e.add_argument("--task-id", action="append")
    e.add_argument("--licenses", type=Path)
    e.add_argument(
        "--exclusions",
        type=Path,
        help="Release-specific task-ID/reason mapping and optional strict-isolation requirement",
    )
    v = sub.add_parser("verify")
    v.add_argument("--folder", type=Path, required=True)
    u = sub.add_parser("publish")
    u.add_argument("--folder", type=Path, required=True)
    u.add_argument("--repo-id", required=True)
    visibility = u.add_mutually_exclusive_group(required=True)
    visibility.add_argument("--public", action="store_true")
    visibility.add_argument("--private", action="store_true")
    u.add_argument("--resume", action="store_true")
    a = p.parse_args()
    if a.command == "export":
        result = export(
            a.bundle,
            a.out,
            a.task_id,
            json.loads(a.licenses.read_text()) if a.licenses else None,
            json.loads(a.exclusions.read_text()) if a.exclusions else None,
        )
    elif a.command == "verify":
        result = verify(a.folder)
    else:
        result = publish(a.folder, a.repo_id, a.public, a.resume, private=a.private)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
