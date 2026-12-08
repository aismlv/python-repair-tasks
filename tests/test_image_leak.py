import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "image_leak", Path(__file__).resolve().parents[1] / "scripts/image_leak.py"
)
image_leak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(image_leak)


def test_removal_uninstalls_vendoring_hosts_and_drops_cache_last():
    steps = image_leak.removal(
        [
            "/root/.cache/uv/archive-v0/x/packaging",
            "/opt/task-venv/lib/python3.12/site-packages/pip/_vendor/packaging",
            "/opt/task-venv/lib/python3.12/site-packages/setuptools/_vendor/platformdirs",
            "/usr/local/lib/python3.12/site-packages/pip/_vendor/packaging",
        ]
    )
    assert steps == [
        "uv pip uninstall -q --offline --python /opt/task-venv/bin/python pip",
        "uv pip uninstall -q --offline --python /opt/task-venv/bin/python setuptools",
        "uv pip uninstall -q --offline --python /usr/local/bin/python3 pip",
        "rm -rf /root/.cache",
    ]


def test_removal_refuses_unknown_copy_location():
    with pytest.raises(ValueError):
        image_leak.removal(["/opt/task-venv/lib/python3.12/site-packages/packaging"])
