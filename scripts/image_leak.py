"""Find and remove copies of a task's own library outside /workspace (evaluator-side; no model).

Task images can hold a newer release of the library under test: an extracted wheel in the uv cache, or a copy vendored
inside pip or setuptools. An agent that searches the filesystem can read the future fix there (3.2 changelog, 16 Nov).

  scan   explicit --module names, or top-level packages/modules in /workspace and /workspace/src (minus tests/docs).
         Detect package dirs and archives for source packages; also detect loose source/stub/bytecode files for standalone
         source modules. Known Typeshed stub-only directories are API metadata, not implementation copies.
         Empty or unrecognizable source scope fails.
  clean  mined tasks with copies: a thin layer that deletes /root/.cache and uninstalls each pip/setuptools that vendors
         the library, then re-scans. Writes an image map in rebuild_images.py's schema with the cleaned image IDs.

usage: uv run python scripts/image_leak.py scan --images TASKS.json --out results/X/scan.jsonl
       uv run python scripts/image_leak.py clean --scan results/scan.jsonl --image-map results/image-map.json --out results/clean-image-v1
TASKS.json maps task id -> image tag or ID.
"""

import argparse
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {
    "tests",
    "test",
    "testing",
    "docs",
    "doc",
    "examples",
    "benchmarks",
    "bench",
    "scripts",
    "script",
    "tools",
    "tasks",
    "utils",
}  # dev dirs, not the library
PYTHONS = {
    "/usr/local/lib/": "/usr/local/bin/python3",
    "/opt/task-venv/lib/": "/opt/task-venv/bin/python",
}

SCAN = r"""
cd /workspace || exit 3
if [ "$#" -gt 0 ]; then
  pkgs=$(printf '%s\n' "$@" | sort -u)
else
  pkgs=""
  for f in */__init__.py */__init__.pyi src/*/__init__.py src/*/__init__.pyi *.py *.pyi src/*.py src/*.pyi; do
    [ -f "$f" ] || continue
    name=${f##*/}
    case "$name" in
      __init__.py|__init__.pyi) parent=${f%/*}; p=${parent##*/} ;;
      *) p=${name%.*} ;;
    esac
    case "$p" in ''|[0-9]*|*[!A-Za-z0-9_]*) continue;; esac
    case " SKIP " in *" $p "*) continue;; esac
    pkgs="$pkgs $p"
  done
  pkgs=$(printf '%s\n' $pkgs | sort -u)
fi
[ -n "$pkgs" ] || { echo 'No library modules discovered; supply explicit modules' >&2; exit 4; }
echo PKGS $pkgs
for p in $pkgs; do
  kind=""
  if [ -d "$p" ] || [ -d "src/$p" ]; then
    kind=package
  else
    for source in "$p.py" "$p.pyi" "$p.pyc" __pycache__/"$p".*.pyc "src/$p.py" "src/$p.pyi" "src/$p.pyc" src/__pycache__/"$p".*.pyc; do
      if [ -f "$source" ]; then kind=module; break; fi
    done
  fi
  [ -n "$kind" ] || { echo "Cannot determine checkout source kind for $p" >&2; exit 5; }
  set -- -iname "$p-*.whl" -o -iname "$p-*.tar.gz"
  if [ "$kind" = module ]; then
    set -- "$@" -o -name "$p.py" -o -name "$p.pyi" -o -name "$p.pyc" -o -name "$p.*.pyc"
  fi
  find / \( -path /proc -o -path /sys -o -path /dev -o -path /workspace \) -prune -o \
    \( -type d -name "$p" -exec sh -c '
      case "$1" in
        */typeshed/stubs/*)
          # Typeshed-only declarations are API metadata, not runtime source.
          # Keep the copy if any implementation, bytecode, binary or symlink exists.
          if [ -f "$1/__init__.pyi" ] && [ -z "$(find "$1" ! -type d \( ! -type f -o ! -name "*.pyi" \) -print -quit)" ]; then exit 1; fi ;;
      esac
      for f in "$1"/__init__.py "$1"/__init__.pyi "$1"/__init__.pyc "$1"/__pycache__/__init__.*.pyc; do [ -f "$f" ] && exit 0; done
      exit 1' sh {} \; -print \) -o \
    \( -type f \( "$@" \) -print \) 2>/dev/null | sed "s/^/COPY /"
done
"""


def module_scope(modules):
    if modules is None:
        return None
    if isinstance(modules, (str, bytes)):
        raise ValueError("Modules must be a nonempty collection of Python module identifiers")
    values = list(modules)
    if not values or any(
        not isinstance(name, str) or not all(part.isidentifier() for part in name.split("."))
        for name in values
    ):
        raise ValueError("Modules must be a nonempty collection of Python module identifiers")
    return sorted({name.split(".")[0] for name in values})


def scan(image, modules=None):
    requested = module_scope(modules)
    script = SCAN.replace("SKIP", " ".join(sorted(SKIP)))
    r = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--entrypoint",
            "sh",
            image,
            "-c",
            script,
            "source-copy-scan",
            *(requested or []),
        ],
        capture_output=True,
        text=True,
        timeout=900,
    )
    if r.returncode:
        raise RuntimeError(f"scan of {image} failed: rc={r.returncode} {r.stderr[-300:]}")
    lines = r.stdout.splitlines()
    pkgs = sorted({p for line in lines if line.startswith("PKGS ") for p in line[5:].split()})
    if not pkgs:
        raise RuntimeError("No library modules scanned; supply explicit modules")
    module_scope(pkgs)
    if requested is not None and pkgs != requested:
        raise RuntimeError("Observed library scan scope differs from explicit modules")
    # uv's editable wheels only point back at /workspace
    return pkgs, sorted(
        {
            line[5:]
            for line in lines
            if line.startswith("COPY ") and ".editable-" not in line and "/editable/" not in line
        }
    )


def scan_cmd(a):
    images = json.loads(a.images.read_text())

    def one(tid):
        try:
            pkgs, copies = scan(images[tid], modules=getattr(a, "module", None))
            return dict(task_id=tid, image=images[tid], packages=pkgs, copies=copies)
        except Exception as e:  # noqa: BLE001  keep the raw denominator
            return dict(task_id=tid, image=images[tid], error=f"{type(e).__name__}: {e}"[:500])

    with ThreadPoolExecutor(a.workers) as ex:
        rows = list(ex.map(one, sorted(images)))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text("".join(json.dumps(r) + "\n" for r in rows))
    print(
        json.dumps(
            dict(
                tasks=len(rows),
                with_copies=sum(bool(r.get("copies")) for r in rows),
                errors=sum("error" in r for r in rows),
            )
        )
    )


def removal(copies):
    """Shell steps: drop the caches and uninstall every pip/setuptools that vendors the library."""
    steps, hosts = [], set()
    for c in copies:
        m = re.match(r"(.*/site-packages)/(pip|setuptools)/_vendor/", c)
        if m:
            python = next((v for k, v in PYTHONS.items() if c.startswith(k)), None)
            if python is None:
                raise ValueError(f"no interpreter removal rule for {c}")
            hosts.add((python, m.group(2)))
        elif not c.startswith("/root/.cache/"):
            raise ValueError(f"no removal rule for {c}")
    for python, host in sorted(hosts):  # uv ships in every image; some venvs have no pip
        steps.append(f"uv pip uninstall -q --offline --python {python} {host}")
    return steps + ["rm -rf /root/.cache"]  # last: uv recreates its cache


def clean_cmd(a):
    a.out.mkdir(parents=True, exist_ok=False)
    found = [json.loads(line) for line in a.scan.read_text().splitlines()]
    todo = {r["task_id"]: r for r in found if r.get("copies")}
    image_map = json.loads(a.image_map.read_text())

    def one(tid):
        rec = image_map["tasks"][tid]
        try:
            packages = module_scope(todo[tid].get("packages"))
            if packages is None:
                raise ValueError("Cleanup requires the explicit recorded scan packages")
            steps = removal(todo[tid]["copies"])
            tag = f"local/repair-clean-task:{tid.lower()}"
            inspected = subprocess.run(
                ["docker", "image", "inspect", rec["rebuilt_tag"]],
                capture_output=True,
                text=True,
                check=True,
            )
            metadata = json.loads(inspected.stdout)[0]
            if metadata["Id"] != rec["rebuilt_image_id"]:
                raise ValueError("Cleanup base tag no longer matches the recorded image")
            platform = metadata["Os"] + "/" + metadata["Architecture"]
            if metadata.get("Variant"):
                platform += "/" + metadata["Variant"]
            dockerfile = f"FROM {rec['rebuilt_tag']}\nRUN {' && '.join(steps)}\n"
            r = subprocess.run(
                ["docker", "build", "--platform", platform, "-q", "-t", tag, "-"],
                input=dockerfile,
                capture_output=True,
                text=True,
                timeout=900,
            )
            if r.returncode:
                raise RuntimeError(r.stderr[-500:])
            image_id = subprocess.run(
                ["docker", "image", "inspect", "--format", "{{.Id}}", tag],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            pkgs, left = scan(image_id, modules=packages)
            return tid, dict(
                rec,
                rebuilt_tag=tag,
                rebuilt_image_id=image_id,
                uncleaned_image_id=rec["rebuilt_image_id"],
                platform=platform,
                source_copy_packages=pkgs,
                clean_steps=steps,
                removed_copies=todo[tid]["copies"],
                copies_after=left,
                status="built" if not left else "clean_failed",
            )
        except Exception as error:
            return tid, dict(rec, status="clean_failed", error=f"{type(error).__name__}: {error}")

    started = datetime.now(timezone.utc).isoformat()
    with ThreadPoolExecutor(a.workers) as ex:
        done = dict(ex.map(one, sorted(todo)))
    tasks = {k: done.get(k, v) for k, v in image_map["tasks"].items()}
    out = dict(
        image_map,
        tasks=tasks,
        cleaned=dict(
            started_utc=started,
            finished_utc=datetime.now(timezone.utc).isoformat(),
            source_map=str(a.image_map.resolve()),
            scan=str(a.scan),
            cleaned=sum(v["status"] == "built" for v in done.values()),
            failed=sorted(k for k, v in done.items() if v["status"] != "built"),
        ),
    )
    (a.out / "image-map.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out["cleaned"], indent=1))


if __name__ == "__main__":
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--images", type=Path, required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--workers", type=int, default=8)
    s.add_argument("--module", action="append", help="Explicit import module to audit (repeatable)")
    c = sub.add_parser("clean")
    c.add_argument("--image-map", type=Path, required=True)
    c.add_argument("--scan", type=Path, required=True, help="scan.jsonl of the mined images")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--workers", type=int, default=8)
    a = p.parse_args()
    {"scan": scan_cmd, "clean": clean_cmd}[a.cmd](a)
