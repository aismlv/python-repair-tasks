"""Audit exact task images before labels are copied into an evaluation container."""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from workflow import command, dump, index, sha

# These immutable ancestor commits contain malformed author-email spacing.
# Their format diagnostic does not imply an unreachable object or leaked fix.
LEGACY_FORMAT_COMMITS = {
    "pallets/werkzeug": {
        "ab3c3bc6f72987f051960393d1f6c5d7bebc84b9",
        "6ea37cd51e15c44c35770ebaa27ae252fef700d7",
        "8f1cb158901c4f64fd5e934813fb670c31c0ec2f",
        "c4e0f1644b1700a3f5eb16fc5aac269af17854f0",
    }
}
FORMAT_ERROR = r"error in commit ([a-f0-9]{40}): missingSpaceBeforeEmail: invalid author/committer line - missing space before email"


def fsck_qualifies(observed, repo):
    """Accept only empty reachability output and explicitly audited old formats."""
    effective = observed.get("fsck", {})
    if effective.get("exit_code") != 0 or effective.get("stdout") or effective.get("stderr"):
        return False
    raw = observed.get("raw_fsck", effective)
    exceptions = observed.get("fsck_metadata_exceptions", [])
    ancestry = observed.get("fsck_exception_ancestry", {})
    if raw.get("exit_code") == 0:
        return raw == effective and not exceptions and not ancestry
    if raw.get("exit_code") != 4 or raw.get("stdout"):
        return False
    lines = raw.get("stderr", "").splitlines()
    matches = [re.fullmatch(FORMAT_ERROR, line) for line in lines]
    if not lines or not all(matches):
        return False
    commits = {match[1] for match in matches}
    return (
        commits <= LEGACY_FORMAT_COMMITS.get(repo.lower(), set())
        and set(exceptions) == commits
        and set(ancestry) == commits
        and all(
            record.get("exit_code") == 0 and not record.get("stdout") and not record.get("stderr")
            for record in ancestry.values()
        )
    )


PROBE = """import importlib,json,pathlib,re,subprocess,sys
base,modules,future,legacy=json.loads(sys.argv[1])
def git(*args):
 r=subprocess.run(['git',*args],cwd='/workspace',capture_output=True,text=True)
 return {'exit_code':r.returncode,'stdout':r.stdout.strip(),'stderr':r.stderr.strip()}
head=git('rev-parse','HEAD');refs=git('for-each-ref','--format=%(refname)');remotes=git('remote');dirty=git('status','--porcelain')
raw_fsck=git('fsck','--no-reflogs','--unreachable');fsck=raw_fsck;exceptions=[];ancestry={}
if raw_fsck['exit_code']==4 and not raw_fsck['stdout']:
 lines=raw_fsck['stderr'].splitlines()
 matches=[re.fullmatch(r'error in commit ([a-f0-9]{40}): missingSpaceBeforeEmail: invalid author/committer line - missing space before email',line) for line in lines]
 if lines and all(matches) and all(m[1] in legacy for m in matches):
  exceptions=sorted({m[1] for m in matches})
  ancestry={ref:git('merge-base','--is-ancestor',ref,base) for ref in exceptions}
  if all(r['exit_code']==0 for r in ancestry.values()):
   fsck=git('-c','fsck.missingSpaceBeforeEmail=ignore','fsck','--no-reflogs','--unreachable')
paths={m:str(pathlib.Path(importlib.import_module(m).__file__).resolve()) for m in modules}
present=[ref for ref in future if ref and git('cat-file','-e',ref+'^{commit}')['exit_code']==0]
labels=[p for p in ('/tests','/solution','/logs/verifier') if pathlib.Path(p).exists()]
okay=all(r['exit_code']==0 for r in (head,refs,remotes,dirty,fsck)) and head['stdout']==base and refs['stdout']=='refs/heads/base' and not remotes['stdout'] and not dirty['stdout'] and not fsck['stdout'] and not fsck['stderr'] and not present and not labels and all(p.startswith('/workspace/') for p in paths.values())
print(json.dumps({'passed':okay,'head':head['stdout'],'refs':refs['stdout'],'remotes':remotes['stdout'],'dirty':dirty['stdout'],'fsck':fsck,'raw_fsck':raw_fsck,'fsck_metadata_exceptions':exceptions,'fsck_exception_ancestry':ancestry,'imports':paths,'future_objects_present':present,'evaluator_directories_present':labels}))
sys.exit(0 if okay else 1)
"""


def audit(row, modules, destination, *, timeout=60):
    if not modules or any(not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", m) for m in modules):
        raise ValueError("Explicit import modules are required for source isolation")
    if type(timeout) is not int or timeout <= 0:
        raise ValueError("Audit timeout must be a positive integer")
    control_path = Path(row["controls"])
    control = json.loads(control_path.read_text())
    if control["task_id"] != row["instance_id"] or not control["qualified"]:
        raise ValueError("Audit requires matching qualified controls")
    task = Path(row["task_dir"])
    hashes = {str(p.relative_to(task)): sha(p) for p in task.rglob("*") if p.is_file()}
    if hashes != control["task_hashes"]:
        raise ValueError("Task changed since controls")
    snapshot = json.loads(Path(row["source_snapshot"]).read_bytes())
    future = [snapshot.get("merge_commit_sha"), snapshot.get("head", {}).get("sha")]
    result = command(
        [
            "docker",
            "run",
            "--rm",
            "--platform",
            control.get("target_platform", "linux/arm64"),
            "--network",
            "none",
            "--memory",
            "512m",
            "--cpus",
            "1",
            "--pids-limit",
            "64",
            control["image_id"],
            "/opt/task-venv/bin/python",
            "-c",
            PROBE,
            json.dumps(
                [
                    row["base_commit"],
                    modules,
                    future,
                    sorted(LEGACY_FORMAT_COMMITS.get(row["repo"].lower(), set())),
                ]
            ),
        ],
        check=False,
        timeout=timeout,
    )
    try:
        observed = json.loads(result.stdout)
    except ValueError:
        observed = {}
    receipt = dict(
        instance_id=row["instance_id"],
        repo=row["repo"],
        image_id=control["image_id"],
        task_hashes=hashes,
        controls_sha256=sha(control_path),
        audit_script_sha256=sha(__file__),
        observed_utc=datetime.now(timezone.utc).isoformat(),
        exit_code=result.returncode,
        observed=observed,
        stderr=result.stderr,
        passed=result.returncode == 0
        and observed.get("passed", False)
        and fsck_qualifies(observed, row["repo"]),
    )
    dump(destination, receipt)
    return receipt


def validate_receipt(task, controls_path, source_path, proof_paths, adjudication_path=None):
    """Validate the task/control/image/proof chain, retaining explicit old exceptions."""
    import tomllib
    from pathlib import PurePosixPath

    from workflow import controls_qualify

    task, controls_path, source_path = Path(task), Path(controls_path), Path(source_path)
    control = json.loads(controls_path.read_text())
    if not controls_qualify(control.get("results", {})):
        raise ValueError("Functional controls do not qualify for isolation")
    actual = {str(p.relative_to(task)): sha(p) for p in task.rglob("*") if p.is_file()}
    if any(p.is_symlink() for p in task.rglob("*")) or actual != control["task_hashes"]:
        raise ValueError("Task assets differ from isolation controls")
    config = tomllib.loads((task / "task.toml").read_text())["metadata"]
    meta = config["repo2env"]
    original = config.get("original_source", {})
    if original.get("snapshot_sha256") != sha(source_path):
        raise ValueError("Source snapshot is not bound to task metadata")
    if original.get("instruction_sha256") != sha(task / "instruction.md"):
        raise ValueError("Instruction hash differs from declared provenance")
    proof_path = next((Path(p) for p in proof_paths if Path(p).is_file()), None)
    if proof_path is None:
        raise ValueError("Missing source-isolation receipt")
    proof = json.loads(proof_path.read_text())
    if (
        proof.get("instance_id") != control["task_id"]
        or control["task_id"] != task.name
        or proof.get("repo") != meta["repo"]
        or proof.get("image_id") != control.get("image_id")
        or proof.get("task_hashes") != actual
        or proof.get("controls_sha256") != sha(controls_path)
    ):
        raise ValueError("Isolation receipt identity/hash/image differs")
    observed = proof.get("observed", {})
    imports = observed.get("imports", {})
    if (
        observed.get("head") != meta["ref"]
        or observed.get("refs") != "refs/heads/base"
        or observed.get("remotes") != ""
        or observed.get("dirty") != ""
        or observed.get("future_objects_present") != []
        or observed.get("evaluator_directories_present") != []
        or not imports
        or not all(
            isinstance(p, str)
            and p.startswith("/workspace/")
            and ".." not in PurePosixPath(p).parts
            for p in imports.values()
        )
    ):
        raise ValueError("Isolation observations do not establish a clean source checkout")
    status = "strict_pass"
    if not (
        proof.get("exit_code") == 0
        and proof.get("stderr") == ""
        and proof.get("passed") is True
        and observed.get("passed") is True
        and fsck_qualifies(observed, meta["repo"])
    ):
        if adjudication_path is None or not Path(adjudication_path).is_file():
            raise ValueError("Source isolation failed without an explicit adjudication")
        adjudication = json.loads(Path(adjudication_path).read_text())
        evidence = adjudication.get("observed", {})
        effective = evidence.get("effective_fsck", {})
        warnings = observed.get("raw_fsck") or observed.get("fsck", {})
        lines = warnings.get("stderr", "").splitlines()
        matches = [
            re.fullmatch(
                r"warning in tree ([a-f0-9]{40}): zeroPaddedFilemode: contains zero-padded file modes",
                line,
            )
            for line in lines
        ]
        trees = set(adjudication.get("tree_ids", []))
        reachable = evidence.get("trees_reachable_from_base", {})
        types = evidence.get("object_types", {})
        if (
            proof.get("exit_code") != 1
            or proof.get("stderr") != ""
            or proof.get("passed") is not False
            or observed.get("passed") is not False
            or adjudication.get("metadata_warning_adjudication_passed") is not True
            or adjudication.get("instance_id") != task.name
            or adjudication.get("image_id") != control["image_id"]
            or adjudication.get("controls_sha256") != sha(controls_path)
            or adjudication.get("task_hashes") != actual
            or adjudication.get("original_strict_proof", {}).get("sha256") != sha(proof_path)
            or evidence.get("passed") is not True
            or warnings.get("exit_code") != 0
            or warnings.get("stdout")
            or not lines
            or not all(matches)
            or {m[1] for m in matches} != trees
            or set(reachable) != trees
            or not all(v is True for v in reachable.values())
            or set(types) != trees
            or any(
                v.get("exit_code") != 0 or v.get("stdout", "").strip() != "tree" or v.get("stderr")
                for v in types.values()
            )
            or effective != dict(exit_code=0, stdout="", stderr="")
        ):
            raise ValueError("Historical metadata adjudication is incomplete or inconsistent")
        status = "historical_metadata_exception"
    return dict(
        status=status,
        receipt=str(proof_path),
        receipt_sha256=sha(proof_path),
        modules=sorted(imports),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--modules", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    modules = {k.lower(): v for k, v in json.loads(args.modules.read_text()).items()}
    rows = json.loads(args.inventory.read_text())["candidates"]
    dump(
        args.out / "run.json",
        dict(
            start_utc=datetime.now(timezone.utc).isoformat(),
            inventory_sha256=sha(args.inventory),
            modules_sha256=sha(args.modules),
            audit_script_sha256=sha(__file__),
            no_llm=True,
            cpu_workers=1,
            scope="Exact preserved images; no source, test, flag or dependency changes.",
        ),
    )
    results = []
    try:
        for row in rows:
            try:
                receipt = audit(
                    row, modules[row["repo"].lower()], args.out / (row["instance_id"] + ".json")
                )
            except Exception as exc:
                receipt = dict(instance_id=row["instance_id"], passed=False, error=str(exc))
                dump(args.out / (row["instance_id"] + ".json"), receipt)
            results.append({k: receipt.get(k) for k in ("instance_id", "passed", "error")})
            dump(
                args.out / "summary.json",
                dict(tasks=len(results), passed=sum(r["passed"] for r in results), results=results),
            )
    finally:
        index(args.out)


if __name__ == "__main__":
    main()
