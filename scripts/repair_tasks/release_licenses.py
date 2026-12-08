"""Collect exact Git notice evidence and reviewed component terms for a release.

Reads Git objects only. It neither imports source repositories nor invents an
SPDX expression for mixed licenses. Manual scope findings remain explicit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

from workflow import dump, sha

REPORT_BASIS = "https://docs.github.com/en/site-policy/github-terms/github-terms-of-service#6-contributions-under-repository-license"
NOTICE = re.compile(
    r"(?i)^(?:licen[cs]e|copying|copyright|notice|authors?|contributors?)(?:[._-].*)?$"
)


def collect(bundle, checkouts_path, review_path, old_licenses_path, out):
    bundle, out = Path(bundle).resolve(), Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / "notices").mkdir()
    checkouts = json.loads(Path(checkouts_path).read_text())
    review = json.loads(Path(review_path).read_text())
    terms = {row["repo"]: row for row in review["repositories_reviewed"]}
    old = json.loads(Path(old_licenses_path).read_text())
    rows = [json.loads(line) for line in (bundle / "task-index.jsonl").read_text().splitlines()]
    groups = defaultdict(list)
    for row in rows:
        groups[(row["repo"], row["base_commit"])].append(row)

    def one(item):
        (repo, ref), tasks = item
        checkout = checkouts[repo]

        def git(*args, check=True):
            result = subprocess.run(["git", *args], cwd=checkout, capture_output=True, timeout=90)
            if check and result.returncode:
                raise ValueError("Missing pinned Git evidence: " + repo + " " + str(args))
            return result

        paths = set(git("ls-tree", "-r", "--name-only", ref).stdout.decode().splitlines())
        patches = {}
        for row in tasks:
            task = bundle / row["task_dir"]
            patches[row["instance_id"]] = (
                (task / "solution/patch.diff").read_text()
                + "\n"
                + (task / "tests/test.sh").read_text()
            )
        touched = set().union(
            *(
                set(re.findall(r"^diff --git a/\S+ b/(.+)$", patch, re.M))
                for patch in patches.values()
            )
        )
        ancestors = {str(parent) for path in touched for parent in PurePosixPath(path).parents}
        notice_paths = {
            path
            for path in paths
            if (
                NOTICE.fullmatch(PurePosixPath(path).name)
                and (str(PurePosixPath(path).parent) in ancestors or "/" not in path)
            )
            or path.startswith("LICENSES/")
        }
        notice_paths |= {
            path for path in ["pyproject.toml", "setup.cfg", "setup.py"] if path in paths
        }
        files = []
        header_paths = []
        supplements = []

        def evidence(path, data, url, role):
            digest = hashlib.sha256(data).hexdigest()
            target = out / "notices" / (digest + ".txt")
            if not target.exists():
                target.write_bytes(data)
            return dict(
                source_path=path,
                url=url,
                sha256=digest,
                notice_path=str(target),
                evidence_role=role,
            )

        for path in sorted(notice_paths):
            files.append(
                evidence(
                    path,
                    git("show", ref + ":" + path).stdout,
                    f"https://github.com/{repo}/blob/{ref}/{path}",
                    "exact-base declaration"
                    if path in ["pyproject.toml", "setup.cfg", "setup.py"]
                    else "exact-base notice",
                )
            )
        for path in sorted(touched & paths):
            body = git("show", ref + ":" + path).stdout
            header = b"".join(body.splitlines(keepends=True)[:100])
            if re.search(
                rb"(?i)copyright|SPDX-License|GNU GENERAL|lesser general|mozilla public|license",
                header,
            ):
                files.append(
                    evidence(
                        path + "#L1-L100",
                        header,
                        f"https://github.com/{repo}/blob/{ref}/{path}#L1-L100",
                        "exact-base affected-file header, first100 lines",
                    )
                )
                header_paths.append(path)
        # Retain changed root license notices at the source PR's merge revision.
        for row in tasks:
            source = json.loads((bundle / row["source"]).read_text())
            merge = source.get("merge_commit_sha")
            if merge and git("cat-file", "-e", merge + "^{commit}", check=False).returncode == 0:
                merge_paths = git("ls-tree", "--name-only", merge).stdout.decode().splitlines()
                for path in merge_paths:
                    if not NOTICE.fullmatch(path):
                        continue
                    data = git("show", merge + ":" + path).stdout
                    if path not in paths or data != git("show", ref + ":" + path).stdout:
                        files.append(
                            evidence(
                                path,
                                data,
                                f"https://github.com/{repo}/blob/{merge}/{path}",
                                "source-merge changed notice; base notice retained too",
                            )
                        )
        if repo == "jaraco/inflect" and "LICENSE" not in paths:
            removal = (
                git("log", "-1", "--format=%H", "--diff-filter=D", ref, "--", "LICENSE")
                .stdout.decode()
                .strip()
            )
            if not removal:
                raise ValueError("Inflect missing historical notice provenance")
            preceding = git("rev-parse", removal + "^").stdout.decode().strip()
            declaration = git("show", ref + ":pyproject.toml").stdout
            if not re.search(rb'license\s*=\s*"MIT"', declaration):
                raise ValueError("Inflect exact-base declaration is not MIT")
            files.append(
                evidence(
                    "LICENSE (preceding SPDX-only migration)",
                    git("show", preceding + ":LICENSE").stdout,
                    f"https://github.com/{repo}/blob/{preceding}/LICENSE",
                    "preceding full MIT notice; exact-base SPDX declaration and copyright header retained",
                )
            )
            supplements.append(
                dict(
                    kind="SPDX-only migration",
                    removal_commit=removal,
                    notice_commit=preceding,
                    basis="License was replaced by an SPDX MIT identifier, not changed to a new license. Retain preceding full notice and exact-base copyright attribution.",
                )
            )
        distinct = {(f["source_path"], f["url"], f["sha256"]): f for f in files}
        files = list(distinct.values())
        scope = terms[repo]
        scope_notes = scope["conditions_and_scope"]
        if repo == "jaraco/inflect":
            scope_notes = (
                "MIT declaration at the exact base, preceding full MIT notice and exact-base copyright attribution retained after the SPDX-only migration."
                if supplements
                else "Full MIT license notice and affected-file copyright attribution retained at this exact base; preserve the copyright, permission and disclaimer."
            )
        result = {}
        for row in tasks:
            key = row["instance_id"]
            patch = patches[key]
            paths_in_task = sorted(set(re.findall(r"^diff --git a/\S+ b/(.+)$", patch, re.M)))
            overrides = [
                signal
                for signal in review.get("scoped_copyleft_signals", [])
                if signal["task_id"] == key
            ]
            result[key] = dict(
                spdx_id=old.get(repo + "@" + ref, {}).get("spdx_id", "NOASSERTION"),
                files=files,
                components=dict(
                    repository_terms=scope["repository_terms"],
                    scope_notes=scope_notes,
                    source_and_test_changes=dict(
                        paths=paths_in_task,
                        affected_header_evidence=[p for p in header_paths if p in paths_in_task],
                        file_overrides=overrides,
                        modification_notice="Reference source and test patches record changes against the pinned base; source PR URL and commit identify their provenance. Dataset packaging changes only Docker parent/cleanup and adds qualification/licensing metadata.",
                    ),
                    original_report=dict(
                        basis="Contribution under the applicable repository license, GitHub Terms D.6; separate contributor agreements and third-party material retain their applicable terms.",
                        source=REPORT_BASIS,
                        limits="No new license grant is made for third-party quotations or linked material; original attribution and component notices remain applicable.",
                    ),
                    verifier=dict(
                        license="Apache-2.0",
                        source="https://github.com/huggingface/Repo2RLEnv/tree/9d8b155766d85f73da6a0c467aec104c821ac49a",
                    ),
                    supplemental_notice_provenance=supplements,
                ),
            )
        return result

    inventory = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(one, groups.items()):
            inventory.update(result)
    dump(out / "licenses.json", inventory)
    dump(
        out / "receipt.json",
        dict(
            tasks=len(rows),
            repository_base_pairs=len(groups),
            repositories=len({r["repo"] for r in rows}),
            script_sha256=sha(__file__),
            review_sha256=sha(review_path),
            source_index_sha256=sha(bundle / "task-index.jsonl"),
            license_inventory_sha256=sha(out / "licenses.json"),
            notice_blobs=len(list((out / "notices").iterdir())),
            report_contribution_basis=REPORT_BASIS,
            scope="Distribution evidence and explicit component terms; not an unrestricted downstream model-training license or an exhaustive origin audit.",
        ),
    )
    return dict(
        tasks=len(inventory), notice_blobs=len(list((out / "notices").iterdir())), output=str(out)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["bundle", "checkouts", "review", "old-licenses", "out"]:
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(collect(args.bundle, args.checkouts, args.review, args.old_licenses, args.out))
    )
