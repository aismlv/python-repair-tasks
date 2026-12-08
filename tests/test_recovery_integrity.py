import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("optimized", [False, True])
def test_modified_task_stops_before_planning_even_under_optimization(tmp_path, optimized):
    bundle = tmp_path / "bundle"
    task = bundle / "evaluator-tasks/task"
    task.mkdir(parents=True)
    (task / "instruction.md").write_text("modified")
    controls = bundle / "provenance/task/controls"
    controls.mkdir(parents=True)
    (controls / "controls.json").write_text(
        json.dumps(dict(task_hashes={"instruction.md": "old-hash"}))
    )
    script = "import sys; from pathlib import Path; from types import SimpleNamespace; sys.path.insert(0,sys.argv[1]); import recovery; recovery.Bundle=lambda p:SimpleNamespace(root=Path(p)); recovery.recover(sys.argv[2],'task',Path(sys.argv[3]))"
    cmd = [
        sys.executable,
        *(["-O"] if optimized else []),
        "-c",
        script,
        str(Path("scripts/repair_tasks").resolve()),
        str(bundle),
        str(tmp_path / "out"),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode != 0 and "Task assets changed since controls" in result.stderr
    assert not (tmp_path / "out/plan.json").exists()
