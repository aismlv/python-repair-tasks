"""Descriptive task and patch metadata; no competition corpus dependency."""

from __future__ import annotations

import re
import statistics
from collections import Counter
from pathlib import Path


def patch_paths(patch):
    return sorted(
        set(re.findall(r"^\+\+\+ b/(.+)$", patch, re.M))
        | set(re.findall(r"^diff --git a/(.*?) b/", patch, re.M))
    )


def describe(text, patch):
    """Indicators are descriptive proxies, not difficulty or leakage judgments."""
    paths = patch_paths(patch)
    symbols = set(re.findall(r"\bdef ([A-Za-z_]\w*)\(", patch))
    return dict(
        chars=len(text),
        words=len(text.split()),
        length_bucket="short_150"
        if len(text) <= 150
        else "medium_500"
        if len(text) <= 500
        else "long",
        code_fence="```" in text,
        html_comment="<!--" in text,
        checklist=bool(re.search(r"(?m)^\s*[-*] \[[ xX]\]", text)),
        github_reference=bool(re.search(r"https?://github\.com/|(?<!\w)#\d+", text)),
        source_link=bool(re.search(r"https?://github\.com/[^\s]+/blob/", text)),
        solution_language=bool(
            re.search(
                r"root cause|suggested fix|so,? to fix|this (?:pr|change) (?:adds|uses|replaces)|\breplace\b|\binstead of\b",
                text,
                re.I,
            )
        ),
        mentions_patch_symbol=any(len(s) >= 4 and s in text for s in symbols),
        mentions_patch_path=any(p in text or Path(p).name in text for p in paths),
        patch_files=len(paths),
        patch_lines=len(patch.splitlines()),
        changed_lines=sum(
            line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
            for line in patch.splitlines()
        ),
    )


def summarize(rows):
    if not rows:
        return dict(n=0)
    flags = [
        "code_fence",
        "html_comment",
        "checklist",
        "github_reference",
        "source_link",
        "solution_language",
        "mentions_patch_symbol",
        "mentions_patch_path",
    ]
    return dict(
        n=len(rows),
        intent=dict(sorted(Counter(r["intent"] for r in rows).items())),
        by_repo=dict(Counter(r["repo"] for r in rows)),
        length_buckets=dict(Counter(r["structure"]["length_bucket"] for r in rows)),
        median_chars=statistics.median(r["structure"]["chars"] for r in rows),
        median_patch_lines=statistics.median(r["structure"]["patch_lines"] for r in rows),
        median_patch_files=statistics.median(r["structure"]["patch_files"] for r in rows),
        indicators={k: sum(r["structure"][k] for r in rows) for k in flags},
    )
