"""Package exact, qualified AMD64 task bytes and their portable build recipes."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path, PurePosixPath

from isolation import validate_receipt
from recovery import FROM, Bundle
from workflow import controls_qualify, dump, sha


def copy_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def bound_file(path, result_path):
    """A successful flag is not a substitute for the original file binding."""
    path, result_path = Path(path).resolve(), Path(result_path).resolve()
    relative = str(path.relative_to(result_path.parent))
    result = json.loads(result_path.read_text())
    expected = result["evidence"].get(relative)
    if not expected or sha(path) != expected:
        raise ValueError("Unbound or changed qualification evidence: " + relative)


def verify_recipe(bundle, original_recipe, folder, records):
    """Allow only recorded parent-tag substitution in pinned portable inputs."""
    root = PurePosixPath(original_recipe["dockerfile"]).parent
    expected = {}
    for original, path in bundle.files.items():
        try:
            relative = str(PurePosixPath(original).relative_to(root))
        except ValueError:
            continue
        expected[relative] = path.read_bytes()
    text = expected["Dockerfile"].decode()
    for tag, digest in original_recipe["parents"].items():
        text = re.sub(
            r"(?m)^FROM " + re.escape(tag) + r"(?=\s|$)", "FROM " + records[digest]["tag"], text
        )
    expected["Dockerfile"] = text.encode()
    actual = {
        str(path.relative_to(folder / "context")): path.read_bytes()
        for path in (folder / "context").rglob("*")
        if path.is_file()
    }
    if actual != expected:
        raise ValueError("Rebuilt recipe inputs differ from frozen recipe")
    installed_key = str(PurePosixPath(original_recipe["original"]).parent / "installed.txt")
    if (folder / "installed.txt").read_text().splitlines() != bundle.files[
        installed_key
    ].read_text().splitlines():
        raise ValueError("Rebuilt dependency inventory differs from frozen versions")


def isolation_settings_map(path, index_path, selected):
    if path is None:
        raise ValueError("Explicit proof-bound isolation settings are required")
    document = json.loads(Path(path).read_text())
    records = document["records"]
    settings = {row["task_id"]: row for row in records}
    if (
        len(settings) != len(records)
        or set(settings) != set(selected)
        or document.get("source_qualification_index_sha256") != sha(index_path)
    ):
        raise ValueError("Isolation settings coverage or source index differs")
    for key, row in settings.items():
        if row.get("source_isolation_sha256") != selected[key]["source_isolation"]["sha256"]:
            raise ValueError("Isolation settings proof identity differs")
        for name in ["isolation_timeout_seconds", "recovery_isolation_timeout_seconds"]:
            if type(row.get(name)) is not int or row[name] <= 0:
                raise ValueError("Isolation settings limits must be positive integers")
        if not row.get("settings_source") or row["settings_source"] not in document.get(
            "sources", {}
        ):
            raise ValueError("Isolation settings source evidence is missing")
    return settings


def package(
    run,
    index_path,
    exclusions_path,
    output,
    quality_review=None,
    additional_result_roots=(),
    source_copy_audit=None,
    isolation_settings=None,
):
    run, output = Path(run).resolve(), Path(output).resolve()
    if output.exists():
        raise ValueError("Use a new immutable output directory")
    allowed_result_roots = [run] + [Path(path).resolve() for path in additional_result_roots]
    index_path, exclusions_path = Path(index_path), Path(exclusions_path)
    index = json.loads(index_path.read_text())
    exclusions = json.loads(exclusions_path.read_text())
    selected = {row["task_id"]: row for row in index["records"]}
    if len(selected) != len(index["records"]):
        raise ValueError("Duplicate qualification task IDs")
    rows = [json.loads(line) for line in (run / "bundle/task-index.jsonl").read_text().splitlines()]
    if set(exclusions["tasks"]) - {row["instance_id"] for row in rows}:
        raise ValueError("Excluded task ID absent from qualification source")
    expected = {row["instance_id"] for row in rows} - set(exclusions["tasks"])
    if set(selected) != expected or any(
        row["status"] != "strict_pass" for row in selected.values()
    ):
        raise ValueError("Qualification index must contain precisely the strict release selection")
    audit = None
    audit_rows = {}
    if source_copy_audit:
        source_copy_audit = Path(source_copy_audit)
        audit = json.loads(source_copy_audit.read_text())
        audit_rows = {row["task_id"]: row for row in audit["records"]}
        if (
            len(audit_rows) != len(audit["records"])
            or set(audit_rows) != set(selected)
            or audit.get("source_index_sha256") != sha(index_path)
            or audit.get("passed") != len(selected)
            or any(
                row.get("passed") is not True
                or row.get("copies")
                or row.get("error")
                or not isinstance(row.get("modules"), list)
                or not row["modules"]
                or row.get("packages") != sorted({name.split(".")[0] for name in row["modules"]})
                for row in audit_rows.values()
            )
        ):
            raise ValueError("Enhanced source-copy audit must bind the complete release selection")
    observed_settings = isolation_settings_map(isolation_settings, index_path, selected)
    environments = {}
    for path in (run / "linux-amd64/environments").glob("*/image.json"):
        record = json.loads(path.read_text())
        if record.get("status") == "built":
            if (
                record["platform"] != "linux/amd64"
                or record["installed_versions_match"] is not True
            ):
                raise ValueError("Bootstrap architecture/version mismatch")
            environments[record["tag"]] = (record, path.parent)
    frozen = Bundle(run / "bundle")
    old_recipes = {}
    for tag in frozen.environments:
        for item in frozen.plan(tag):
            old_recipes[item["metadata"]["image_digest"]] = item
    records_by_original = {
        record["original_image_id"]: record for record, _ in environments.values()
    }
    output.mkdir(parents=True)
    portable_images = {}
    visited = set()
    active = set()

    def recipe(tag):
        if tag in visited:
            return
        if tag in active:
            raise ValueError("Cyclic bootstrap graph")
        if tag not in environments:
            raise ValueError("Missing tested bootstrap: " + tag)
        active.add(tag)
        record, folder = environments[tag]
        original_recipe = old_recipes[record["original_image_id"]]
        if any(record[name] != original_recipe["metadata"][name] for name in ["repo", "ref"]):
            raise ValueError("Bootstrap source identity differs from frozen recipe")
        verify_recipe(frozen, original_recipe, folder, records_by_original)
        text = (folder / "context/Dockerfile").read_text()
        parents = [parent for parent in FROM.findall(text) if parent.startswith("local/")]
        for parent in parents:
            recipe(parent)
        digest = record["image_id"].removeprefix("sha256:")
        source_id = "/portable/recipes/" + digest
        destination = output / "provenance/environments" / digest
        destination.mkdir(parents=True)
        for source in (folder / "context").rglob("*"):
            if source.is_file():
                relative = source.relative_to(folder / "context")
                if source.is_symlink() or "repo" in relative.parts or ".git" in relative.parts:
                    raise ValueError("Unexpected source checkout in recipe inputs")
                copy_file(source, destination / "context" / relative)
        copy_file(folder / "installed.txt", destination / "installed.txt")
        metadata = dict(
            repo=record["repo"],
            ref=record["ref"],
            platform="linux/amd64",
            image_tag=tag,
            image_digest=record["image_id"],
            dockerfile_sha256=sha(destination / "context/Dockerfile"),
        )
        # A bootstrap with submodules records the same initialization requirement.
        if original_recipe["metadata"].get("submodules"):
            metadata["submodules"] = True
        if parents:
            metadata["parents"] = [
                {
                    "source_metadata": "/portable/recipes/"
                    + environments[parent][0]["image_id"].removeprefix("sha256:")
                    + "/image.json"
                }
                for parent in parents
            ]
        dump(destination / "image.json", metadata)
        files = {
            str(path.relative_to(destination)): dict(
                path=source_id + "/" + str(path.relative_to(destination)), sha256=sha(path)
            )
            for path in sorted(destination.rglob("*"))
            if path.is_file()
        }
        portable_images[tag] = dict(
            image_digest=record["image_id"],
            repo=record["repo"],
            ref=record["ref"],
            platform="linux/amd64",
            files=files,
        )
        active.remove(tag)
        visited.add(tag)

    exported = []
    coverage = []
    for row in rows:
        key = row["instance_id"]
        if key not in selected:
            continue
        chosen = selected[key]
        original_path = Path(chosen["original_result"]["path"])
        if not any(original_path.resolve().is_relative_to(root) for root in allowed_result_roots):
            raise ValueError("Original result outside explicitly allowed qualification roots")
        if sha(original_path) != chosen["original_result"]["sha256"]:
            raise ValueError("Original result hash changed")
        original = json.loads(original_path.read_text())
        if original.get("task_id") != key or original.get("platform") != "linux/amd64":
            raise ValueError("Qualification result task/platform identity differs")
        if not original["dependency_versions_match"] or not original["source_copy_hygiene"]:
            raise ValueError("Qualification does not establish version/source-copy checks")
        attempt = original_path.parent / "attempts/0001"
        task = attempt / "task" / key
        controls_path = Path(chosen["controls"]["path"])
        proof_path = Path(chosen["source_isolation"]["path"])
        for path, expected_hash in [
            (controls_path, chosen["controls"]["sha256"]),
            (proof_path, chosen["source_isolation"]["sha256"]),
        ]:
            if sha(path) != expected_hash:
                raise ValueError("Qualification receipt hash changed")
        control = json.loads(controls_path.read_text())
        if control["target_platform"] != "linux/amd64" or not controls_qualify(control["results"]):
            raise ValueError("Controls are not qualified AMD64 controls")
        source = run / "bundle" / row["source"]
        receipt = validate_receipt(task, controls_path, source, [proof_path])
        if receipt["status"] != "strict_pass":
            raise ValueError("Strict isolation is required")
        scan_path = attempt / "source-copy-scan.json"
        bound_file(scan_path, original_path)
        bound_file(attempt / "image.json", original_path)
        scan = json.loads(scan_path.read_text())
        if (
            scan["image_id"] != control["image_id"]
            or not scan["passed"]
            or scan.get("remaining_copies")
        ):
            raise ValueError("Source-copy evidence does not bind the tested image")
        if scan["copies"] and "remaining_copies" not in scan:
            raise ValueError("Source copies lack completed cleanup evidence")
        if audit:
            audited = audit_rows[key]
            modules = sorted(json.loads(proof_path.read_text())["observed"]["imports"])
            if (
                audited["image_id"] != control["image_id"]
                or audited["modules"] != modules
                or audited.get("packages") != sorted({name.split(".")[0] for name in modules})
            ):
                raise ValueError("Enhanced source-copy audit image/module identity differs")
        parent = FROM.search((task / "environment/Dockerfile").read_text())[1]
        tested_build = json.loads((attempt / "image.json").read_text())
        if environments[parent][0]["image_id"] != tested_build["environment_image_id"]:
            raise ValueError("Portable bootstrap does not bind the tested task parent")
        recipe(parent)
        shutil.copytree(task, output / "evaluator-tasks" / key)
        provenance = output / "provenance" / key
        copy_file(source, provenance / "source.json")
        copy_file(controls_path, provenance / "controls/controls.json")
        copy_file(proof_path, provenance / "final-isolation.json")
        copy_file(scan_path, provenance / "source-copy-scan.json")
        settings = json.loads((controls_path.parent / "run.json").read_text())
        settings_path = controls_path.parent / "run.json"
        if controls_path.resolve().is_relative_to(original_path.parent):
            bound_file(settings_path, original_path)
        else:
            followup = Path(chosen["followup_result"]["path"])
            if sha(followup) != chosen["followup_result"]["sha256"]:
                raise ValueError("Follow-up result changed")
            bound_file(settings_path, followup)
        # Exact aggregate counters are enough for the public bundle; full logs stay local.
        for condition in ["nop", "oracle", "oracle-repeat"]:
            details = controls_path.parent / condition / "reward-details.json"
            if details.exists():
                copy_file(details, provenance / "controls" / condition / "reward-details.json")
        qualification = dict(
            schema_version=1,
            platform="linux/amd64",
            strict_isolation=True,
            image_id=control["image_id"],
            controls_sha256=sha(controls_path),
            source_isolation_sha256=sha(proof_path),
            source_copy_scan_sha256=sha(scan_path),
            bootstrap_versions_match=True,
            source_copy_hygiene=True,
            test_timeout_seconds=settings["limits"]["test_timeout_seconds"],
            isolation_timeout_seconds=observed_settings[key]["isolation_timeout_seconds"],
            recovery_isolation_timeout_seconds=observed_settings[key][
                "recovery_isolation_timeout_seconds"
            ],
            qualification_settings_sha256=sha(isolation_settings),
            execution="AMD64 emulation on ARM64 macOS Docker Desktop",
            qualification_utc=control["end_utc"],
            generation_metadata="task.toml preserves original generator metadata; this receipt records subsequent qualification",
        )
        if audit:
            qualification["enhanced_source_copy_audit_sha256"] = sha(source_copy_audit)
        dump(provenance / "qualification.json", qualification)
        exported.append(
            dict(
                row,
                image_id=control["image_id"],
                image_tag=scan["tag"],
                controls="provenance/" + key + "/controls/controls.json",
                controls_sha256=sha(controls_path),
                source="provenance/" + key + "/source.json",
                qualification="provenance/" + key + "/qualification.json",
                qualification_sha256=sha(provenance / "qualification.json"),
            )
        )
        coverage.append(
            dict(
                task_id=key,
                repo=row["repo"],
                platform="linux/amd64",
                controls_sha256=sha(controls_path),
                source_isolation_sha256=sha(proof_path),
                image_id=control["image_id"],
                test_timeout_seconds=qualification["test_timeout_seconds"],
                isolation_timeout_seconds=qualification["isolation_timeout_seconds"],
                recovery_isolation_timeout_seconds=qualification[
                    "recovery_isolation_timeout_seconds"
                ],
            )
        )
    dump(output / "provenance/environments.json", dict(images=portable_images))
    (output / "task-index.jsonl").write_text("".join(json.dumps(row) + "\n" for row in exported))
    dump(output / "release-exclusions.json", exclusions)
    if quality_review:
        copy_file(Path(quality_review), output / "quality-review.json")
    if audit:
        copy_file(source_copy_audit, output / "source-copy-audit.json")
    copy_file(Path(isolation_settings), output / "qualification-settings.json")
    dump(
        output / "qualification.json",
        dict(
            schema_version=1,
            tasks=len(exported),
            platform="linux/amd64",
            statuses={"strict_pass": len(exported)},
            execution="AMD64 emulation on ARM64 macOS Docker Desktop",
            records=coverage,
            source_qualification_index_sha256=sha(index_path),
            exclusions_sha256=sha(exclusions_path),
        ),
    )
    bundle = Bundle(output)
    for tag in portable_images:
        bundle.plan(tag)
    dump(
        output / "complete.json",
        dict(
            export_complete=True,
            exported_tasks=len(exported),
            platform="linux/amd64",
            fresh_qualification_packaged=True,
            script_sha256=sha(__file__),
            source_qualification_index_sha256=sha(index_path),
            exclusions_applied=sorted(exclusions["tasks"]),
        ),
    )
    return dict(
        tasks=len(exported),
        repositories=len({row["repo"] for row in exported}),
        bootstrap_recipes=len(portable_images),
        output=str(output),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qualification-run", type=Path, required=True)
    parser.add_argument("--qualification-index", type=Path, required=True)
    parser.add_argument("--exclusions", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--quality-review", type=Path)
    parser.add_argument(
        "--isolation-settings",
        type=Path,
        required=True,
        help="Proof-bound observed isolation limits and separate recovery recommendations",
    )
    parser.add_argument(
        "--source-copy-audit",
        type=Path,
        help="Complete enhanced copy audit bound to the selected images and import scopes",
    )
    parser.add_argument(
        "--additional-result-root",
        type=Path,
        action="append",
        default=[],
        help="Explicit trusted local root for preserved follow-up task results",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            package(
                args.qualification_run,
                args.qualification_index,
                args.exclusions,
                args.out,
                args.quality_review,
                args.additional_result_root,
                args.source_copy_audit,
                args.isolation_settings,
            )
        )
    )
