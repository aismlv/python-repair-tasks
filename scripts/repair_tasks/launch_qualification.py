"""Launch one qualification phase under macOS launchd, with no automatic restart."""

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path


def launcher_path():
    directories = [
        str(Path(value).parent)
        for name in ("docker", "git", "docker-credential-desktop")
        if (value := shutil.which(name))
    ]
    return ":".join(
        dict.fromkeys(directories + ["/opt/homebrew/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    )


def launch(out, phase, python):
    out = Path(out).resolve()
    folder = out / ("launch-" + phase + "-" + uuid.uuid4().hex[:8])
    folder.mkdir()
    label = "org.python-repair.qualify." + uuid.uuid4().hex[:12]
    domain = "gui/" + str(os.getuid())
    script = out / "tooling/scripts/repair_tasks/qualify.py"
    command = [
        "/usr/bin/caffeinate",
        "-i",
        str(Path(python).absolute()),
        "-u",
        str(script),
        "run",
        "--out",
        str(out),
        "--phase",
        phase,
    ]
    payload = dict(
        Label=label,
        ProgramArguments=command,
        WorkingDirectory=str(out),
        RunAtLoad=True,
        StandardOutPath=str(folder / "stdout.log"),
        StandardErrorPath=str(folder / "stderr.log"),
        EnvironmentVariables=dict(PATH=launcher_path(), PYTHONDONTWRITEBYTECODE="1"),
    )
    plist = folder / "job.plist"
    plist.write_bytes(plistlib.dumps(payload))
    subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)
    status = subprocess.run(
        ["launchctl", "print", domain + "/" + label], check=True, capture_output=True, text=True
    )
    observed = [
        line.strip()
        for line in status.stdout.splitlines()
        if line.strip().startswith(("state =", "pid =", "last exit code =", "runs ="))
    ]
    record = dict(
        label=label,
        domain=domain,
        phase=phase,
        command=command,
        status=observed,
        output=str(out),
        logs=str(folder),
        supervisor="launchd",
        automatic_restart=False,
        started_utc=datetime.now(timezone.utc).isoformat(),
    )
    (folder / "receipt.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--phase", choices=["pilot", "all"], required=True)
    p.add_argument("--python", type=Path, default=Path(sys.executable))
    a = p.parse_args()
    launch(a.out, a.phase, a.python)
