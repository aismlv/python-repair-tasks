"""General collection helpers; no benchmark-specific sampling or exclusions."""

import json


def comparison_rows(path):
    return (
        [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path else []
    )


def split_general(rows, validation_repos=()):
    """Retain every qualified variant; keep families and requested repos together."""
    ids = [r["instance_id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("Repeated task identity")
    reserved = {r.lower() for r in validation_repos}
    validation_families = {r["family"] for r in rows if r["repo"].lower() in reserved}
    validation = sorted(r["instance_id"] for r in rows if r["family"] in validation_families)
    training = sorted(set(ids) - set(validation))
    return dict(
        training=training,
        validation=validation,
        supplementary=[],
        actual_size=len(rows),
        requested_size=len(rows),
        whole_validation_repositories_observed=len(reserved & {r["repo"].lower() for r in rows}),
        reserved_repositories=sorted(reserved),
        validation_is_blind=False,
        method="All qualified records; no competition caps or composition targets. Whole-family holdout for explicit repositories.",
    )
