"""`Docker compose pull` in the deploy role retries on a transient network error.

CI flake (release gate run 194): ``docker compose pull`` failed once with
``net/http: timeout awaiting response headers`` against a registry and turned a
whole scenario red. The pull is idempotent, so it is retried (3 attempts,
20 s apart) until it exits 0. Semantics unchanged otherwise: same command,
same ``changed_when``, same register name.

Run: ``pytest tests/python/test_deploy_compose_pull_retry.py``
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_TASKS = REPO_ROOT / "ansible" / "roles" / "deploy" / "tasks" / "main.yml"


def _pull_task() -> dict:
    for t in yaml.safe_load(DEPLOY_TASKS.read_text()):
        if t.get("name") == "Docker compose pull":
            return t
    raise AssertionError("task 'Docker compose pull' not found")


def test_pull_retries_three_times_with_pause():
    t = _pull_task()
    assert t["retries"] == 3
    assert t["delay"] == 20


def test_pull_retries_until_rc_zero():
    t = _pull_task()
    assert t["until"] == "compose_pull.rc == 0"


def test_pull_keeps_command_register_and_changed_when():
    t = _pull_task()
    assert t["ansible.builtin.command"]["cmd"] == "docker compose pull"
    assert t["register"] == "compose_pull"
    assert "Pull complete" in t["changed_when"]
