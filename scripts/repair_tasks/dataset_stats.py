"""Summarize a release without executing task code or exposing patch examples."""

import argparse
import json
import math
import re
import statistics
import tarfile
import tomllib
from collections import Counter
from pathlib import Path


def distribution(values):
    values = sorted(values)
    return dict(
        min=values[0],
        median=statistics.median(values),
        p90=values[math.ceil(0.9 * len(values)) - 1],
        max=values[-1],
        total=sum(values),
    )


def summarize(folder):
    folder = Path(folder)
    rows = [
        json.loads(line)
        for line in (folder / "data/tasks.jsonl").read_text().splitlines()
        if line.strip()
    ]
    manifest = json.loads((folder / "manifest.json").read_text())
    repos = Counter(r["repo"] for r in rows)
    families = Counter(r["family_id"] for r in rows)
    dates = []
    pipelines = Counter()
    proofs = Counter()
    baseline_extra_failures = 0
    with tarfile.open(folder / "task-assets.tar.gz") as archive:
        for item in archive:
            if item.name.startswith("evaluator-tasks/") and item.name.endswith("/task.toml"):
                meta = tomllib.loads(archive.extractfile(item).read().decode())["metadata"][
                    "repo2env"
                ]
                pipelines[meta["pipeline"]] += 1
                label = meta[meta["pipeline"]]
                date = label.get("pr_merged_at") or label.get("commit_date")
                if date:
                    dates.append(date[:10])
            elif item.name.endswith(("/final-isolation.json", "/controls/source-isolation.json")):
                proof = json.load(archive.extractfile(item))
                proofs["receipts"] += 1
                proofs["passed" if proof.get("passed") else "not_passed"] += 1
            elif item.name.endswith("/controls/controls.json"):
                control = json.load(archive.extractfile(item))
                baseline_extra_failures += bool(
                    control["results"]["nop"]["details"].get("untracked_failed_count", 0)
                )
    files = [len(set(re.findall(r"^diff --git a/.*? b/(.+)$", r["patch"], re.M))) for r in rows]
    changed = [
        sum(
            line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
            for line in r["patch"].splitlines()
        )
        for r in rows
    ]
    family_repos = {
        family: {r["repo"] for r in rows if r["family_id"] == family} for family in families
    }
    family_partitions = {
        family: {r["historical_partition"] for r in rows if r["family_id"] == family}
        for family in families
    }
    return dict(
        tasks=len(rows),
        repositories=len(repos),
        unique_repair_families=len(families),
        extra_variants_beyond_one_per_family=len(rows) - len(families),
        unique_repository_base_pairs=len({(r["repo"], r["base_commit"]) for r in rows}),
        intents=dict(Counter(r["intent"] for r in rows)),
        historical_partitions=dict(Counter(r["historical_partition"] for r in rows)),
        repositories_by_task_count=dict(repos.most_common()),
        family_size_distribution=dict(Counter(families.values())),
        families_spanning_repositories=sum(len(v) > 1 for v in family_repos.values()),
        families_spanning_historical_partitions=sum(len(v) > 1 for v in family_partitions.values()),
        families_spanning_training_and_validation=sum(
            {"training", "validation"} <= v for v in family_partitions.values()
        ),
        source_patch_files=distribution(files),
        source_changed_lines=distribution(changed),
        one_file_source_patches=sum(n == 1 for n in files),
        multi_file_source_patches=sum(n > 1 for n in files),
        report_characters=distribution([len(r["problem_statement"]) for r in rows]),
        fail_to_pass_tests=distribution([len(r["fail_to_pass"]) for r in rows]),
        pass_to_pass_tests=distribution([len(r["pass_to_pass"]) for r in rows]),
        extracted_test_patch_records=sum(bool(r["test_patch"]) for r in rows),
        pipelines=dict(pipelines),
        merge_dates=dict(
            known=len(dates),
            earliest=min(dates) if dates else None,
            latest=max(dates) if dates else None,
        ),
        source_license_labels=dict(Counter(r["source_license"] for r in rows)),
        source_notice_urls_present=sum(bool(r["source_license_urls"]) for r in rows),
        historical_isolation_receipts=dict(proofs),
        isolation_statuses=dict(Counter(r.get("isolation_status", "unrecorded") for r in rows)),
        tasks_with_additional_unchanged_baseline_failures=baseline_extra_failures,
        release_file_bytes={
            str(p.relative_to(folder)): p.stat().st_size for p in folder.rglob("*") if p.is_file()
        },
        asset_archive_sha256=manifest["archive_sha256"],
        limitations=[
            "Historical partitions are provenance, not a new recommended or pristine split.",
            "Related task variants are not independent observations; keep whole families and repositories together.",
            "F2P/P2P totals count task-test occurrences, not unique tests across repositories.",
            "Targeted controls and hashes do not establish exhaustive semantic correctness; see qualification receipts for tested platform, scope and recovery coverage.",
            "Pipeline task.toml dates are preserved mining metadata; missing dates are reported, not inferred.",
            "Patch file counts use git diff headers, including documentation and changelog paths.",
            "License labels are descriptive detections, not a blanket license or an AND/OR interpretation.",
        ],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder", type=Path, required=True)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    data = summarize(a.folder)
    text = json.dumps(data, indent=2) + "\n"
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text)
    print(text)
