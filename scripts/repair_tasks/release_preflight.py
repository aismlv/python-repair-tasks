"""Offline release audit: membership, evidence, privacy boundaries and HF loading."""

from __future__ import annotations

import argparse
import json
import re
import tarfile
import tempfile
from collections import Counter
from pathlib import Path

from hub_dataset import checked_task, verify
from recovery import Bundle
from workflow import dump, sha

PATTERNS = {
    "private_key": rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    "github_token": rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,})\b",
    "huggingface_token": rb"\bhf_[A-Za-z0-9]{30,}\b",
    "aws_access_key": rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "credential_url": rb"https?://[^\s/:]+:[^\s/@]+@",
    "personal_workspace_path": rb"/(?:Users|home)/[A-Za-z0-9_.-]+/",
}


def inspect_release(folder, output, *, load_hf=False, privacy_review=None):
    folder = Path(folder).resolve()
    verification = verify(folder)
    records = [json.loads(line) for line in (folder / "data/tasks.jsonl").read_text().splitlines()]
    inputs = [
        json.loads(line) for line in (folder / "data/agent-inputs.jsonl").read_text().splitlines()
    ]
    expected = {row["instance_id"] for row in records}
    if len(expected) != len(records):
        raise ValueError("Duplicate task IDs")
    if {row["instance_id"] for row in inputs} != expected or len(inputs) != len(records):
        raise ValueError("Agent/full record membership differs")
    if any(
        set(row) != {"instance_id", "repo", "base_commit", "problem_statement"} for row in inputs
    ):
        raise ValueError("Evaluator labels in agent-input columns")
    full = {row["instance_id"]: row for row in records}
    for row in inputs:
        if row != {key: full[row["instance_id"]][key] for key in row}:
            raise ValueError("Agent statement/source identity differs")
    notices = json.loads((folder / "source-notices.json").read_text())
    if set(notices["tasks"]) != expected:
        raise ValueError("Notice-index membership differs")
    accepted = (
        json.loads(Path(privacy_review).read_text()).get("accepted_findings", [])
        if privacy_review
        else []
    )
    accepted_keys = {
        (row["member"], row["pattern"], row["sha256"]) for row in accepted if row.get("reason")
    }
    findings = []

    def scan_bytes(name, data):
        for kind, pattern in PATTERNS.items():
            if re.search(pattern, data):
                findings.append(
                    dict(
                        member=name,
                        pattern=kind,
                        sha256=__import__("hashlib").sha256(data).hexdigest(),
                    )
                )

    for path in folder.rglob("*"):
        if path.is_file() and path.name != "task-assets.tar.gz":
            scan_bytes("release/" + str(path.relative_to(folder)), path.read_bytes())
    with tempfile.TemporaryDirectory(prefix="repair-release-preflight-") as temporary:
        bundle = Path(temporary) / "bundle"
        bundle.mkdir()
        with tarfile.open(folder / "task-assets.tar.gz") as archive:
            for item in archive:
                data = archive.extractfile(item).read()
                scan_bytes(item.name, data)
            archive.extractall(bundle, filter="data")
        rows = [json.loads(line) for line in (bundle / "task-index.jsonl").read_text().splitlines()]
        if {row["instance_id"] for row in rows} != expected or len(rows) != len(expected):
            raise ValueError("Recovery-index membership differs")
        qualified = json.loads((bundle / "qualification.json").read_text())
        if {row["task_id"] for row in qualified["records"]} != expected:
            raise ValueError("Fresh qualification coverage differs")
        audit_path = bundle / "source-copy-audit.json"
        audit = json.loads(audit_path.read_text())
        audited = {row["task_id"]: row for row in audit["records"]}
        if (
            set(audited) != expected
            or len(audited) != len(audit["records"])
            or audit.get("passed") != len(expected)
            or not qualified.get("source_qualification_index_sha256")
            or audit.get("source_index_sha256") != qualified["source_qualification_index_sha256"]
            or any(
                row.get("passed") is not True or row.get("copies") or row.get("error")
                for row in audited.values()
            )
        ):
            raise ValueError("Enhanced source-copy audit coverage differs")
        exclusions = json.loads((folder / "release-exclusions.json").read_text())
        if set(exclusions["tasks"]) & expected:
            raise ValueError("Excluded task in release")
        for directory in ["evaluator-tasks", "provenance"]:
            if any((bundle / directory / key).exists() for key in exclusions["tasks"]):
                raise ValueError("Excluded per-task artifact in release")
        for row in rows:
            task, source, control_path, checked = checked_task(bundle, row)
            record = full[row["instance_id"]]
            proof = json.loads(
                (bundle / "provenance" / row["instance_id"] / "final-isolation.json").read_text()
            )
            descriptor = json.loads(
                (bundle / "provenance" / row["instance_id"] / "qualification.json").read_text()
            )
            scoped = audited[row["instance_id"]]
            if (
                descriptor.get("enhanced_source_copy_audit_sha256") != sha(audit_path)
                or scoped["image_id"] != checked["tested_image_id"]
                or scoped["modules"] != sorted(proof["observed"]["imports"])
                or scoped.get("packages")
                != sorted({name.split(".")[0] for name in proof["observed"]["imports"]})
            ):
                raise ValueError("Enhanced source-copy image/module/receipt binding differs")
            if (
                checked["tested_platform"] != "linux/amd64"
                or checked["isolation_status"] != "strict_pass"
            ):
                raise ValueError("Release task lacks strict AMD64 qualification")
            if any(checked[key] != record[key] for key in checked):
                raise ValueError("Exported task differs from checked assets: " + row["instance_id"])
            if not record.get("license_components"):
                raise ValueError("Missing component licensing")
        portable = Bundle(bundle)
        if any(
            record.get("platform") != "linux/amd64" for record in portable.environments.values()
        ):
            raise ValueError("Non-AMD64 recipe in release")
        for tag in portable.environments:
            portable.plan(tag)
        result = dict(
            verified=True,
            tasks=len(records),
            repositories=len({r["repo"] for r in records}),
            strict_amd64_tasks=len(records),
            bootstrap_recipes=len(portable.environments),
            agent_input_fields=["instance_id", "repo", "base_commit", "problem_statement"],
            component_license_records=len(notices["tasks"]),
            release_verification=verification,
            semantic_review_counts=dict(Counter(r["statement_review"]["status"] for r in records)),
            privacy_findings=findings,
            checksums_sha256=sha(folder / "checksums.json"),
        )
        if load_hf:
            from datasets import get_dataset_config_names, get_dataset_split_names, load_dataset

            configs = get_dataset_config_names(str(folder))
            if set(configs) != {"full", "agent_inputs"}:
                raise ValueError("HF configurations differ")
            if any(get_dataset_split_names(str(folder), name) != ["train"] for name in configs):
                raise ValueError("HF split names differ")
            loaded = {
                name: load_dataset(
                    str(folder), name, split="train", cache_dir=str(Path(temporary) / "hf-cache")
                )
                for name in configs
            }
            if any(len(data) != len(records) for data in loaded.values()):
                raise ValueError("HF row count differs")
            default = load_dataset(
                str(folder), split="train", cache_dir=str(Path(temporary) / "hf-cache")
            )
            if (
                default.features != loaded["full"].features
                or default.to_list() != loaded["full"].to_list()
            ):
                raise ValueError("HF default configuration is not the full view")
            if set(loaded["agent_inputs"].column_names) != set(inputs[0]):
                raise ValueError("HF agent fields differ")
            result["hf_loading"] = dict(
                configurations=configs,
                split="train",
                default_configuration="full",
                rows={name: len(data) for name, data in loaded.items()},
                verified=True,
            )
    # Do not print matches or secret-shaped values. Unreviewed findings fail closed.
    result["reviewed_privacy_findings"] = [
        row for row in findings if (row["member"], row["pattern"], row["sha256"]) in accepted_keys
    ]
    result["unreviewed_privacy_findings"] = [
        row
        for row in findings
        if (row["member"], row["pattern"], row["sha256"]) not in accepted_keys
    ]
    result["verified"] = not result["unreviewed_privacy_findings"]
    dump(output, result)
    if result["unreviewed_privacy_findings"]:
        raise ValueError("Review privacy findings (locations and hashes only) before release")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--load-hf", action="store_true")
    parser.add_argument("--privacy-review", type=Path)
    args = parser.parse_args()
    result = inspect_release(
        args.folder, args.out, load_hf=args.load_hf, privacy_review=args.privacy_review
    )
    print(
        json.dumps(
            {
                key: value
                for key, value in result.items()
                if key
                not in [
                    "privacy_findings",
                    "reviewed_privacy_findings",
                    "unreviewed_privacy_findings",
                ]
            },
            indent=2,
        )
    )
