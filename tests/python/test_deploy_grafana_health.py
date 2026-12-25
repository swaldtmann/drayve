"""Tests for the Grafana health check at the end of roles/deploy.

``docker compose up -d`` succeeds even when Grafana exits right after the
start, and "Verify containers are running" only prints ``docker compose ps``.
A deploy therefore ended with ``failed=0`` while Grafana was in a restart loop.
The last step of the role now waits for HTTP 200 from ``/api/health``.

The tests run the REAL tail of ``tasks/main.yml`` (handler flush + health
check) as a small role, against a fake ``docker`` on PATH.

Run: ``pytest tests/python/test_deploy_grafana_health.py``
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = REPO_ROOT / "ansible" / "roles" / "deploy" / "tasks"

FAKE_DOCKER = """\
#!/bin/sh
echo "$*" >> "$FAKE_DOCKER_CALLS"
case "$*" in
  *"exec -T grafana"*)
    if [ "$FAKE_HEALTH" = 200 ]; then printf 200; exit 0; fi
    if [ "$FAKE_HEALTH" = 503 ]; then printf 503; exit 0; fi
    echo "container is restarting" >&2; exit 1 ;;
  *logs*)
    echo "logger=settings level=info msg=Starting"
    echo "Error: contact point does not exist" ;;
  *" ps "*) echo "Restarting (1) 5 seconds ago" ;;
esac
"""


@pytest.fixture(scope="module", autouse=True)
def ansible_available() -> None:
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not on PATH")


def _run(tmp_path: Path, health: str, *args: str, **extra_vars: object) -> tuple[subprocess.CompletedProcess[str], str]:
    tail = yaml.safe_load((TASKS_DIR / "main.yml").read_text())[-2:]
    role_tasks = tmp_path / "roles" / "tail" / "tasks"
    role_tasks.mkdir(parents=True)
    (role_tasks / "main.yml").write_text(yaml.safe_dump(tail, sort_keys=False))
    health_tasks = TASKS_DIR / "grafana_health.yml"
    if health_tasks.exists():
        shutil.copy(health_tasks, role_tasks)
    playbook = tmp_path / "play.yml"
    playbook.write_text(
        yaml.safe_dump([{"hosts": "all", "connection": "local", "gather_facts": False, "roles": ["tail"]}])
    )
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir()
    fake.write_text(FAKE_DOCKER)
    fake.chmod(0o755)
    calls = tmp_path / "calls"
    calls.touch()
    variables = {
        "ansible_become": False,
        "drayve_user": "drayve",
        "drayve_deploy_dir": str(tmp_path),
        "_grafana_health_retries": 1,
        "monitoring_services": {"grafana": True},
        **extra_vars,
    }
    env = {
        **os.environ,
        "PATH": f"{fake.parent}:{os.environ['PATH']}",
        "FAKE_DOCKER_CALLS": str(calls),
        "FAKE_HEALTH": health,
    }
    result = subprocess.run(
        ["ansible-playbook", "-i", "myhost,", str(playbook), "-e", json.dumps(variables), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    return result, calls.read_text()


COMPOSE_UP = {"compose_up": {"rc": 0}}


def test_health_check_is_last_and_handlers_are_flushed_before():
    flush, check = yaml.safe_load((TASKS_DIR / "main.yml").read_text())[-2:]
    assert flush.get("ansible.builtin.meta") == "flush_handlers"
    assert check.get("ansible.builtin.import_tasks") == "grafana_health.yml"


def test_healthy_grafana_passes(tmp_path):
    result, calls = _run(tmp_path, "200", **COMPOSE_UP)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "/api/health" in calls


@pytest.mark.parametrize("health", ["down", "503"])
def test_broken_grafana_fails_with_state_and_log_errors(tmp_path, health):
    result, _ = _run(tmp_path, health, **COMPOSE_UP)
    assert result.returncode != 0, result.stdout
    assert "Grafana does not answer /api/health with 200" in result.stdout
    assert "Restarting (1)" in result.stdout
    assert "Error: contact point does not exist" in result.stdout
    assert "level=info" not in result.stdout
    # one log line per output line, not one long string
    assert "\nError: contact point does not exist\n" in result.stdout


def test_tags_monitoring_checks_an_existing_stack(tmp_path):
    result, calls = _run(
        tmp_path, "down", "--tags", "monitoring", _compose_file={"stat": {"exists": True}}
    )
    assert result.returncode != 0, result.stdout
    assert "/api/health" in calls


@pytest.mark.parametrize(
    ("args", "extra_vars"),
    [
        (["--check"], COMPOSE_UP),
        (["--tags", "crowdsec"], COMPOSE_UP),
        (["--tags", "monitoring"], {"_compose_file": {"stat": {"exists": False}}}),
        ([], {**COMPOSE_UP, "monitoring_services": {"grafana": False}}),
    ],
    ids=["check-mode", "tags-crowdsec", "tags-monitoring-before-first-deploy", "grafana-off"],
)
def test_health_check_is_skipped(tmp_path, args, extra_vars):
    result, calls = _run(tmp_path, "down", *args, **extra_vars)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ""
