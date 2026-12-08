from types import SimpleNamespace

import pytest

import workflow


def test_matching_image_platform_is_checked_without_running_task_code(monkeypatch):
    calls = []

    def command(args):
        calls.append(args)
        return SimpleNamespace(stdout="linux/amd64\n")

    monkeypatch.setattr(workflow, "command", command)
    assert workflow.require_image_platform("sha256:example", "linux/amd64") == "linux/amd64"
    assert calls[0][:3] == ["docker", "image", "inspect"]


def test_mismatched_image_platform_cannot_be_reported_as_requested_arch(monkeypatch):
    monkeypatch.setattr(workflow, "command", lambda _: SimpleNamespace(stdout="linux/arm64\n"))
    with pytest.raises(ValueError, match="differs from requested"):
        workflow.require_image_platform("sha256:example", "linux/amd64")
