"""Retain license notices from each task's exact public source commit."""

import argparse
import hashlib
import json
import re
import subprocess
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def collect(bundle, checkouts, out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    (out / "notices").mkdir()
    rows = [json.loads(x) for x in (Path(bundle) / "task-index.jsonl").read_text().splitlines()]
    identities = sorted({(r["repo"], r["base_commit"]) for r in rows})

    def one(identity):
        repo, ref = identity
        checkout = checkouts.get(repo)
        record = dict(repo=repo, base_commit=ref, files=[], spdx_id="NOASSERTION")
        if not checkout:
            return repo + "@" + ref, dict(record, error="No local checkout")
        result = subprocess.run(
            ["git", "ls-tree", "--name-only", ref], cwd=checkout, capture_output=True, text=True
        )
        if result.returncode:
            return repo + "@" + ref, dict(record, error="Pinned commit unavailable in checkout")
        names = [
            x
            for x in result.stdout.splitlines()
            if re.match(r"(?i)^(licen[cs]e|copying|notice)([._-].*)?$", x)
        ]
        if not names and "pyproject.toml" in result.stdout.splitlines():
            names = ["pyproject.toml"]
            record["evidence_kind"] = (
                "package license declaration; no standalone notice at this commit"
            )
        detected = set()
        for name in names:
            blob = subprocess.run(
                ["git", "show", ref + ":" + name], cwd=checkout, capture_output=True
            )
            if blob.returncode:
                continue
            digest = hashlib.sha256(blob.stdout).hexdigest()
            path = out / "notices" / (digest + ".txt")
            path.write_bytes(blob.stdout)
            text = blob.stdout.decode(errors="replace").lower()
            if name == "pyproject.toml":
                declaration = tomllib.loads(blob.stdout.decode()).get("project", {}).get("license")
                if isinstance(declaration, str):
                    record["spdx_id"] = declaration
            if "apache license" in text and "version 2.0" in text:
                detected.add("Apache-2.0")
            if "permission is hereby granted, free of charge" in text:
                detected.add("MIT")
            if "redistribution and use in source and binary forms" in text:
                detected.add("BSD-3-Clause" if "neither the name" in text else "BSD-2-Clause")
            if "python software foundation license" in text:
                detected.add("PSF-2.0")
            if "mozilla public license" in text and "2.0" in text:
                detected.add("MPL-2.0")
            record["files"].append(
                dict(
                    source_path=name,
                    url=f"https://github.com/{repo}/blob/{ref}/{name}",
                    sha256=digest,
                    notice_path=str(path.resolve()),
                )
            )
        record["detected_license_ids"] = sorted(detected)
        # Multiple texts do not establish an AND/OR expression. Keep the originals.
        if len(detected) == 1:
            record["spdx_id"] = next(iter(detected))
        record["attribution_note"] = (
            "License-text detection is descriptive; original notices determine applicable terms."
        )
        return repo + "@" + ref, record

    with ThreadPoolExecutor(max_workers=8) as pool:
        records = dict(pool.map(one, identities))
    (out / "licenses.json").write_text(json.dumps(records, indent=2) + "\n")
    summary = dict(
        identities=len(records),
        with_notices=sum(bool(r["files"]) for r in records.values()),
        unresolved=[k for k, r in records.items() if not r["files"]],
    )
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle", type=Path, required=True)
    p.add_argument("--checkouts", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    print(json.dumps(collect(a.bundle, json.loads(a.checkouts.read_text()), a.out), indent=2))
