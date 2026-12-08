"""Recover task environments from portable recipe files; requalify every rebuilt image."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from workflow import command, controls, dump, index, sha

FROM = re.compile(r"(?m)^FROM\s+(\S+)")


def parent_links(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key.endswith("_metadata") and isinstance(item, str):
                yield item
            elif isinstance(item, (dict, list)):
                yield from parent_links(item)
    elif isinstance(value, list):
        for item in value:
            yield from parent_links(item)


class Bundle:
    """Original absolute paths are identifiers only, never host file locations."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.environments = json.loads((self.root / "provenance/environments.json").read_text())[
            "images"
        ]
        self.files = {}
        for record in self.environments.values():
            folder = (
                self.root
                / "provenance/environments"
                / record["image_digest"].removeprefix("sha256:")
            )
            for name, item in record["files"].items():
                relative = PurePosixPath(name)
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError("Unsafe portable environment path")
                path = (folder / name).resolve()
                if not path.is_relative_to(self.root) or sha(path) != item["sha256"]:
                    raise ValueError("Portable recipe file hash/path differs: " + name)
                prior = self.files.get(item["path"])
                if prior and sha(prior) != item["sha256"]:
                    raise ValueError("Conflicting saved source identifier")
                self.files[item["path"]] = path
        self.metadata = {}
        for original, path in self.files.items():
            if PurePosixPath(original).name == "image.json":
                data = json.loads(path.read_text())
                if data.get("image_digest") and data.get("image_tag"):
                    self.metadata[original] = data

    def original_key(self, value):
        if value in self.files:
            return value
        if not PurePosixPath(value).is_absolute():
            matches = [key for key in self.files if key.endswith("/" + value.removeprefix("./"))]
            if len(matches) == 1:
                return matches[0]
        raise ValueError("Source identifier has no portable copy: " + value)

    def recipe(self, tag, child=None):
        expected = self.environments.get(tag, {}).get("image_digest")
        digest = re.search(r"-([a-f0-9]{64})$", tag)
        expected = expected or ("sha256:" + digest[1] if digest else None)
        candidates = []
        for original, data in self.metadata.items():
            if (
                data["image_digest"] == expected
                if expected
                else data["image_tag"] == tag or data["image_tag"].startswith(tag + "-")
            ):
                parent = PurePosixPath(original).parent
                for dockerfile in (str(parent / "context/Dockerfile"), str(parent / "Dockerfile")):
                    if dockerfile in self.files:
                        if sha(self.files[dockerfile]) != data["dockerfile_sha256"]:
                            raise ValueError("Recorded Dockerfile hash differs")
                        candidates.append(
                            dict(original=original, metadata=data, dockerfile=dockerfile)
                        )
                        break
        if child:
            links = set()
            for value in parent_links(child["metadata"]):
                try:
                    links.add(self.original_key(value))
                except ValueError:
                    continue
            preferred = [row for row in candidates if row["original"] in links]
            if preferred:
                candidates = preferred
        if not candidates:
            raise ValueError("No complete saved recipe for " + tag)
        identities = {row["metadata"]["image_digest"] for row in candidates}
        if len(identities) != 1:
            raise ValueError("Ambiguous parent recipe for " + tag)
        return sorted(candidates, key=lambda row: row["original"])[0]

    def plan(self, tag):
        result, visited, active = [], set(), set()

        def visit(row):
            key = row["metadata"]["image_digest"]
            if key in active:
                raise ValueError("Cyclic environment recipe")
            if key in visited:
                return
            active.add(key)
            row = dict(row, parents={})
            text = self.files[row["dockerfile"]].read_text()
            for parent in FROM.findall(text):
                if parent.startswith("local/"):
                    recipe = self.recipe(parent, row)
                    row["parents"][parent] = recipe["metadata"]["image_digest"]
                    visit(recipe)
            active.remove(key)
            visited.add(key)
            result.append(row)

        visit(self.recipe(tag))
        return result

    def context(self, recipe, destination):
        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=False)
        original_root = PurePosixPath(recipe["dockerfile"]).parent
        for original, portable in self.files.items():
            try:
                relative = PurePosixPath(original).relative_to(original_root)
            except ValueError:
                continue
            if ".." in relative.parts or relative.is_absolute():
                raise ValueError("Unsafe build input")
            target = destination / str(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(portable, target)
        return destination


def recovery_timeouts(qualification):
    test_timeout = qualification.get("test_timeout_seconds", 180)
    observed_timeout = qualification.get("isolation_timeout_seconds", 60)
    recovery_timeout = qualification.get("recovery_isolation_timeout_seconds", observed_timeout)
    if any(
        type(value) is not int or value <= 0
        for value in (test_timeout, observed_timeout, recovery_timeout)
    ):
        raise ValueError("Qualification timeouts must be positive integers")
    return test_timeout, recovery_timeout


def recover(bundle_path, task_id, output):
    bundle = Bundle(bundle_path)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    shutil.copy2(__file__, output / "recovery.py")
    task_source = bundle.root / "evaluator-tasks" / task_id
    if task_source.parent != bundle.root / "evaluator-tasks" or not task_source.is_dir():
        raise ValueError("Unknown accepted task ID")
    source_control = json.loads(
        (bundle.root / "provenance" / task_id / "controls/controls.json").read_text()
    )
    expected = source_control["task_hashes"]
    if {
        str(p.relative_to(task_source)): sha(p) for p in task_source.rglob("*") if p.is_file()
    } != expected:
        raise ValueError("Task assets changed since controls")
    source_record = next(
        json.loads(line)
        for line in (bundle.root / "task-index.jsonl").read_text().splitlines()
        if json.loads(line)["instance_id"] == task_id
    )
    from hub_dataset import checked_task
    from isolation import validate_receipt

    checked_task(bundle.root, source_record)
    original_proof = validate_receipt(
        task_source,
        bundle.root / "provenance" / task_id / "controls/controls.json",
        bundle.root / "provenance" / task_id / "source.json",
        [
            bundle.root / "provenance" / task_id / "final-isolation.json",
            bundle.root / "provenance" / task_id / "controls/source-isolation.json",
        ],
        bundle.root / "provenance" / task_id / "historical-metadata-adjudication.json",
    )
    qualification_path = bundle.root / "provenance" / task_id / "qualification.json"
    if (
        bool(source_record.get("qualification_sha256") or source_record.get("qualification"))
        != qualification_path.exists()
    ):
        raise ValueError("Indexed qualification receipt is missing or unindexed")
    qualification = (
        json.loads(qualification_path.read_text()) if qualification_path.exists() else {}
    )
    if qualification_path.exists() and source_record.get("qualification_sha256") != sha(
        qualification_path
    ):
        raise ValueError("Qualification settings differ from the bundle index")
    test_timeout, audit_timeout = recovery_timeouts(qualification)
    original_dockerfile = (task_source / "environment/Dockerfile").read_text()
    tag = FROM.search(original_dockerfile)[1]
    plan = bundle.plan(tag)
    dump(
        output / "run.json",
        dict(
            start_utc=datetime.now(timezone.utc).isoformat(),
            bundle=str(bundle.root),
            task_id=task_id,
            old_image_id=source_record["image_id"],
            script_sha256=sha(__file__),
            no_llm=True,
            no_host_task_execution=True,
            condition="Fresh no-cache bootstrap builds from portable files and public pinned source commits. No old local task/bootstrap images reused. New image IDs and controls; original labels/tests/flags unchanged.",
        ),
    )
    dump(output / "plan.json", plan)
    built = {}
    version_checks = []
    all_versions_match = None
    try:
        for number, recipe in enumerate(plan):
            meta = recipe["metadata"]
            folder = output / "bootstrap" / f"{number:02d}"
            folder.mkdir(parents=True)
            context = bundle.context(recipe, folder / "context")
            text = (context / "Dockerfile").read_text()
            for parent_tag, parent_id in recipe["parents"].items():
                text = re.sub(
                    r"(?m)^FROM " + re.escape(parent_tag) + r"(?=\s|$)",
                    "FROM " + built[parent_id]["tag"],
                    text,
                )
            (context / "Dockerfile").write_text(text)
            if re.search(r"(?m)^COPY\s+repo(?:\s|/)", text):
                repo, ref = meta["repo"], meta["ref"]
                if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(
                    r"[0-9a-f]{40}", ref
                ):
                    raise ValueError("Invalid frozen source identity")
                command(
                    [
                        "git",
                        "clone",
                        "--no-single-branch",
                        "https://github.com/" + repo + ".git",
                        context / "repo",
                    ],
                    folder / "clone.log",
                    timeout=600,
                )
                if command(
                    ["git", "cat-file", "-e", ref + "^{commit}"], cwd=context / "repo", check=False
                ).returncode:
                    command(
                        ["git", "fetch", "origin", ref],
                        folder / "fetch-bootstrap.log",
                        cwd=context / "repo",
                        timeout=180,
                    )
                command(
                    ["git", "checkout", "--detach", ref],
                    folder / "checkout.log",
                    cwd=context / "repo",
                )
                if repo.lower() == source_record["repo"].lower():
                    base = source_record["base_commit"]
                    if command(
                        ["git", "cat-file", "-e", base + "^{commit}"],
                        cwd=context / "repo",
                        check=False,
                    ).returncode:
                        command(
                            ["git", "fetch", "origin", base],
                            folder / "fetch-task-base.log",
                            cwd=context / "repo",
                            timeout=180,
                        )
                if meta.get("submodules"):
                    command(
                        ["git", "submodule", "update", "--init", "--recursive"],
                        folder / "submodules.log",
                        cwd=context / "repo",
                        timeout=600,
                    )
                if (
                    command(["git", "rev-parse", "HEAD"], cwd=context / "repo").stdout.strip()
                    != ref
                ):
                    raise ValueError("Recovered source revision differs")
            rebuilt_tag = (
                "local/repair-recovered:"
                + hashlib.sha256(str(output).encode()).hexdigest()[:10]
                + "-"
                + meta["image_digest"][7:19]
            )
            command(
                [
                    "docker",
                    "build",
                    "--no-cache",
                    "--platform",
                    meta["platform"],
                    "-t",
                    rebuilt_tag,
                    context,
                ],
                folder / "build.log",
                timeout=1200,
            )
            image_id = command(
                ["docker", "image", "inspect", "--format", "{{.Id}}", rebuilt_tag]
            ).stdout.strip()
            installed = command(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--memory",
                    "3g",
                    "--cpus",
                    "4",
                    rebuilt_tag,
                    "uv",
                    "pip",
                    "freeze",
                    "--python",
                    "/opt/task-venv/bin/python",
                ]
            ).stdout
            (folder / "installed.txt").write_text(installed)
            original_installed = str(PurePosixPath(recipe["original"]).parent / "installed.txt")
            old_installed = bundle.files.get(original_installed)
            same = (
                old_installed.read_text().splitlines() == installed.splitlines()
                if old_installed
                else None
            )
            version_checks.append(
                dict(
                    original_image_id=meta["image_digest"],
                    new_image_id=image_id,
                    installed_versions_match=same,
                )
            )
            built[meta["image_digest"]] = dict(
                tag=rebuilt_tag, image_id=image_id, platform=meta["platform"]
            )
            dump(
                folder / "image.json",
                dict(
                    built[meta["image_digest"]],
                    old_image_id=meta["image_digest"],
                    repo=meta["repo"],
                    ref=meta["ref"],
                    installed_versions_match=same,
                ),
            )
        all_versions_match = all(row["installed_versions_match"] is True for row in version_checks)
        if not all_versions_match:
            raise RuntimeError(
                "Rebuilt bootstrap dependency versions differ or lack a saved inventory"
            )
        rebuilt = built[bundle.recipe(tag)["metadata"]["image_digest"]]
        task = output / "tasks" / task_id
        shutil.copytree(task_source, task)
        (task / "environment/Dockerfile").write_text(
            FROM.sub(
                lambda m: "FROM " + rebuilt["tag"] if m[1] == tag else m[0], original_dockerfile
            )
        )
        changed = {
            str(p.relative_to(task))
            for p in task.rglob("*")
            if p.is_file() and sha(p) != expected[str(p.relative_to(task))]
        }
        if changed != {"environment/Dockerfile"}:
            raise ValueError("Recovered task assets changed beyond the parent image")
        task_tag = rebuilt["tag"] + "-task"
        command(
            [
                "docker",
                "build",
                "--no-cache",
                "--network",
                "none",
                "--platform",
                rebuilt["platform"],
                "-t",
                task_tag,
                task / "environment",
            ],
            output / "task-build.log",
            timeout=600,
        )
        # Test the recipe's selected architecture and prove source-copy hygiene on
        # the actual recovered agent image before labels are added.
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from image_leak import scan

        packages, copies = scan(task_tag, modules=original_proof["modules"])
        dump(
            output / "source-copy-scan.json",
            dict(
                image_id=command(
                    ["docker", "image", "inspect", "--format", "{{.Id}}", task_tag]
                ).stdout.strip(),
                packages=packages,
                copies=copies,
                passed=not copies,
            ),
        )
        if copies:
            raise ValueError("Recovered image contains library copies outside the checkout")
        if qualification and qualification["platform"] != rebuilt["platform"]:
            raise ValueError("Recovery platform differs from qualified release")
        controls(
            argparse.Namespace(
                task=task,
                out=output / "controls",
                platform=rebuilt["platform"],
                image=task_tag,
                test_timeout=test_timeout,
            )
        )
        control = json.loads((output / "controls/controls.json").read_text())
        modules = original_proof["modules"]
        from isolation import audit

        proof = audit(
            dict(
                instance_id=task_id,
                repo=source_record["repo"],
                base_commit=source_record["base_commit"],
                task_dir=str(task),
                controls=str(output / "controls/controls.json"),
                source_snapshot=str(bundle.root / "provenance" / task_id / "source.json"),
            ),
            modules,
            output / "source-isolation.json",
            timeout=audit_timeout,
        )
        summary = dict(
            completed_utc=datetime.now(timezone.utc).isoformat(),
            task_id=task_id,
            bootstrap_layers=len(plan),
            functional_controls_qualified=control["qualified"],
            strict_isolation_passed=proof["passed"],
            source_copy_hygiene=True,
            platform=rebuilt["platform"],
            test_timeout_seconds=test_timeout,
            isolation_timeout_seconds=audit_timeout,
            version_checks=version_checks,
            final_bootstrap_versions_match=version_checks[-1]["installed_versions_match"],
            all_bootstrap_versions_match=all_versions_match,
            new_task_image_id=control["image_id"],
            original_task_image_id=source_record["image_id"],
            unchanged_task_assets_except_parent=True,
            qualified=bool(control["qualified"] and proof["passed"] and all_versions_match),
        )
        dump(output / "done.json", summary)
        if not summary["qualified"]:
            raise RuntimeError(
                "Rebuilt environment does not fully requalify; inspect preserved controls/version/isolation results"
            )
        return summary
    except BaseException as error:
        dump(
            output / "failure.json",
            dict(
                error=str(error),
                type=type(error).__name__,
                version_checks=version_checks,
                all_bootstrap_versions_match=all_versions_match,
            ),
        )
        raise
    finally:
        index(output)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("plan")
    a.add_argument("--bundle", type=Path, required=True)
    a.add_argument("--out", type=Path, required=True)
    a = sub.add_parser("recover")
    a.add_argument("--bundle", type=Path, required=True)
    a.add_argument("--task-id", required=True)
    a.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if args.command == "plan":
        bundle = Bundle(args.bundle)
        results = {}
        for tag in bundle.environments:
            plan = bundle.plan(tag)
            results[tag] = dict(layers=len(plan), recipes=[row["dockerfile"] for row in plan])
        dump(args.out, dict(environments=len(results), results=results))
        print(json.dumps(dict(environments=len(results))))
    else:
        print(json.dumps(recover(args.bundle, args.task_id, args.out)))


if __name__ == "__main__":
    main()
