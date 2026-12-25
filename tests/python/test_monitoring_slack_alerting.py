"""Tests for the Slack critical-alert contact point and the root-policy routing.

Drayve has two independent, off-by-default Grafana alert delivery channels
besides Grafana's own default: the SMTP email contact point (gated on
``grafana_smtp_host``, see ``test_monitoring_smtp_alerting.py``) and a Slack
contact point (``type: slack``, gated on the ``grafana_slack_token`` secret
var) that receives severity=critical alerts. Without SMTP a second Slack
contact point (``slack-default``) is the root receiver and gets the rest.

``policies.yaml`` is the file that points Grafana's root policy at a receiver.
It is deployed whenever SMTP or Slack is configured; a host with neither never
gets one and Grafana falls back to its own built-in default receiver. That
built-in receiver must never be named in ``policies.yaml``: its name depends on
the Grafana version (``grafana-default-email`` up to 12.3, ``empty`` since
12.4) and on the version that created the database, and Grafana exits at start
when the root policy names a receiver that does not exist.

Six things are covered here, 1-4 mirroring an existing test's approach:

1. ``docker-compose.yml.j2`` only emits ``SLACK_TOKEN`` for the grafana
   container when ``grafana_slack_token`` is set, independent of the SMTP
   gate (isolated-snippet + anchor-test approach, same as
   ``test_monitoring_smtp_alerting.py``).
2. ``ansible.builtin.assert`` fails fast when ``grafana_slack_token`` is set
   but ``grafana_alert_slack_channel`` is empty.
3. The cross-tag delete-guard also protects
   ``contact-points-slack-critical.yaml``.
4. The ``policies.yaml`` deploy task (root receiver ``grafana-smtp-email``
   when SMTP is set, else ``slack-default`` from the same Slack contact-point
   file -- never an undefined receiver; plus a severity=critical route to
   ``slack-critical`` with ``continue: true`` when Slack is set) fires
   whenever SMTP or Slack is configured. The removal task only deletes
   ``policies.yaml`` when SMTP and Slack are both unset (it must not clobber
   a policies.yaml that SMTP/Slack still need), and the guard matches.
5. The alerting tasks of the REAL ``tasks/main.yml`` are run for all four
   SMTP/Slack combinations: every receiver named in ``policies.yaml`` has to
   be defined in a rendered contact-point file.
6. Molecule keeps scenarios that start a real Grafana with Slack only and with
   SMTP + Slack; no unit test can tell whether Grafana accepts the files.

Run: ``pytest tests/python/test_monitoring_slack_alerting.py``
"""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_TEMPLATE = REPO_ROOT / "ansible" / "templates" / "docker-compose.yml.j2"
ENV_TEMPLATE = REPO_ROOT / "ansible" / "templates" / "env.j2"
TASKS_FILE = REPO_ROOT / "ansible" / "roles" / "monitoring" / "tasks" / "main.yml"


# ============================================================
# 1. docker-compose.yml.j2 — SLACK_TOKEN follows grafana_slack_token
# ============================================================

_GRAFANA_ENV_SNIPPET = (
    "{% if grafana_smtp_host | default('') | length > 0 %}\n"
    "      - GF_SMTP_ENABLED=true\n"
    "{% endif %}\n"
    "{% if grafana_slack_token | default('') | length > 0 %}\n"
    "      - SLACK_TOKEN=${SLACK_TOKEN}\n"
    "{% endif %}\n"
)


def _render_env_snippet(
    *,
    grafana_slack_token: str = "",
    grafana_smtp_host: str = "",
) -> str:
    env = Environment(undefined=StrictUndefined, keep_trailing_newline=True)
    template = env.from_string(_GRAFANA_ENV_SNIPPET)
    return template.render(
        grafana_slack_token=grafana_slack_token,
        grafana_smtp_host=grafana_smtp_host,
    )


def test_no_slack_token_emits_no_slack_env_var():
    out = _render_env_snippet()
    assert "SLACK_TOKEN" not in out


def test_slack_token_set_emits_slack_env_var():
    out = _render_env_snippet(grafana_slack_token="xoxb-test")
    assert "SLACK_TOKEN=${SLACK_TOKEN}" in out


def test_slack_gate_is_independent_of_smtp_gate():
    """Both channels are additive — setting one must not imply or exclude the
    other."""
    out = _render_env_snippet(grafana_smtp_host="smtp.example.com")
    assert "GF_SMTP_ENABLED=true" in out
    assert "SLACK_TOKEN" not in out

    out = _render_env_snippet(
        grafana_smtp_host="smtp.example.com",
        grafana_slack_token="xoxb-test",
    )
    assert "GF_SMTP_ENABLED=true" in out
    assert "SLACK_TOKEN=${SLACK_TOKEN}" in out


def test_compose_template_actually_gates_slack_env_var():
    """Anchor test: the production template was changed, not just this snippet."""
    text = COMPOSE_TEMPLATE.read_text()
    assert "{% if grafana_slack_token | default('') | length > 0 %}" in text
    assert "- SLACK_TOKEN=${SLACK_TOKEN}" in text


def test_env_template_emits_slack_token_unconditionally_with_empty_default():
    """env.j2 always writes SLACK_TOKEN to .env, empty by default — same
    idiom as GRAFANA_SMTP_*."""
    text = ENV_TEMPLATE.read_text()
    assert "SLACK_TOKEN={{ grafana_slack_token | default('') }}" in text


# ============================================================
# 2-4 — ansible-playbook wrapper tests (assert, deploy, root policy, guards)
# ============================================================

SECRETS_SENTINEL_TASKS = """\
            # --- roles/secrets/tasks/main.yml (relevant subset) ---
            - name: Check for host secrets file
              ansible.builtin.stat:
                path: "{{ ops_secrets_root }}/deploy/{{ inventory_hostname }}/secrets.yml"
              register: secrets_file
              tags: [secrets]

            - name: Load host secrets (plaintext/quickstart)
              ansible.builtin.include_vars:
                file: "{{ ops_secrets_root }}/deploy/{{ inventory_hostname }}/secrets.yml"
                name: host_secrets
              when: secrets_file.stat.exists
              tags: [secrets]

            - name: Set secret variables
              ansible.builtin.set_fact:
                grafana_smtp_host: "{{ host_secrets.grafana_smtp_host | default('') }}"
                grafana_slack_token: "{{ host_secrets.grafana_slack_token | default('') }}"
              when: secrets_file.stat.exists
              no_log: true
              tags: [secrets]

            - name: Mark secret facts as loaded (cross-tag guard sentinel)
              ansible.builtin.set_fact:
                drayve_secrets_facts_loaded: true
              when: secrets_file.stat.exists
              tags: [secrets]
"""

# Inlines the exact task sequence from roles/monitoring/tasks/main.yml
# (Slack assert + deploy + root policy + cross-tag guard + removal), same
# approach as test_monitoring_smtp_alerting.py.
SLACK_AND_ROOT_POLICY_TASKS = """\
            # --- roles/monitoring/tasks/main.yml ---
            - name: Assert Grafana alert Slack channel is configured when Slack token is set
              ansible.builtin.assert:
                that:
                  - grafana_alert_slack_channel | default('') | length > 0
                fail_msg: "grafana_slack_token is set but grafana_alert_slack_channel is empty."
              when: _mon_grafana and (grafana_slack_token | default('') | length > 0)
              tags: [monitoring, alerting]

            - name: Deploy Grafana alert contact point (Slack critical)
              ansible.builtin.copy:
                dest: "{{ drayve_deploy_dir }}/alerting/contact-points-slack-critical.yaml"
                content: |
                  apiVersion: 1
                  contactPoints:
                    - orgId: 1
                      name: slack-critical
                      receivers:
                        - uid: slack-critical-1
                          type: slack
                          settings:
                            recipient: '{{ grafana_alert_slack_channel }}'
                            token: $SLACK_TOKEN
                            username: '{{ grafana_alert_slack_username }}'
                  {% if grafana_smtp_host | default('') | length == 0 %}
                    - orgId: 1
                      name: slack-default
                      receivers:
                        - uid: slack-default-1
                          type: slack
                          settings:
                            recipient: '{{ grafana_alert_slack_channel }}'
                            token: $SLACK_TOKEN
                            username: '{{ grafana_alert_slack_username }}'
                  {% endif %}
              when: _mon_grafana and (grafana_slack_token | default('') | length > 0)
              register: grafana_alert_slack_contact_point
              tags: [monitoring, alerting]

            - name: "Deploy Grafana alert policy (root: SMTP email + Slack critical)"
              ansible.builtin.copy:
                dest: "{{ drayve_deploy_dir }}/alerting/policies.yaml"
                content: |
                  apiVersion: 1

                  policies:
                    - orgId: 1
                      receiver: {{ 'grafana-smtp-email' if (grafana_smtp_host | default('') | length > 0) else 'slack-default' }}
                      group_by: ['alertname', 'severity']
                      group_wait: 30s
                      group_interval: 5m
                      repeat_interval: 4h
                  {% if grafana_slack_token | default('') | length > 0 %}
                      routes:
                        - receiver: slack-critical
                          matchers:
                            - severity = critical
                          continue: true
                  {% endif %}
              when: >-
                _mon_grafana and
                ((grafana_smtp_host | default('') | length > 0) or
                 (grafana_slack_token | default('') | length > 0))
              register: grafana_alert_root_policy
              tags: [monitoring, alerting]

            - name: Check for host secrets file (cross-tag guard)
              ansible.builtin.stat:
                path: "{{ ops_secrets_root }}/deploy/{{ inventory_hostname }}/secrets.yml"
              register: _mon_secrets_file_check
              when: _mon_grafana
              tags: [monitoring, alerting]

            - name: Check for existing Grafana alert policy file (cross-tag guard)
              ansible.builtin.stat:
                path: "{{ drayve_deploy_dir }}/alerting/policies.yaml"
              register: _mon_alert_policies_precheck
              when: _mon_grafana
              tags: [monitoring, alerting]

            - name: Check for existing Grafana alert contact-point file (Slack critical) (cross-tag guard)
              ansible.builtin.stat:
                path: "{{ drayve_deploy_dir }}/alerting/contact-points-slack-critical.yaml"
              register: _mon_alert_slack_contact_point_precheck
              when: _mon_grafana
              tags: [monitoring, alerting]

            - name: Guard — fail instead of deleting Grafana alert config when secrets weren't loaded
              ansible.builtin.assert:
                that:
                  - >-
                    not (
                      _mon_secrets_file_check.stat.exists and
                      drayve_secrets_facts_loaded is not defined and
                      (grafana_smtp_host | default('') | length == 0) and
                      (grafana_slack_token | default('') | length == 0) and
                      (_mon_alert_policies_precheck.stat.exists | default(false))
                    )
                  - >-
                    not (
                      _mon_secrets_file_check.stat.exists and
                      drayve_secrets_facts_loaded is not defined and
                      (grafana_slack_token | default('') | length == 0) and
                      (_mon_alert_slack_contact_point_precheck.stat.exists | default(false))
                    )
                fail_msg: |
                  Secrets not loaded -- monitoring deploy run without the `secrets` tag?
              when: _mon_grafana
              tags: [monitoring, alerting]

            - name: Remove Grafana alert policy when neither SMTP nor Slack is configured
              ansible.builtin.file:
                path: "{{ drayve_deploy_dir }}/alerting/policies.yaml"
                state: absent
              when: >-
                _mon_grafana and
                (grafana_smtp_host | default('') | length == 0) and
                (grafana_slack_token | default('') | length == 0)
              tags: [monitoring, alerting]

            - name: Remove Grafana alert contact point (Slack critical) when Slack not configured
              ansible.builtin.file:
                path: "{{ drayve_deploy_dir }}/alerting/contact-points-slack-critical.yaml"
                state: absent
              when: _mon_grafana and (grafana_slack_token | default('') | length == 0)
              tags: [monitoring, alerting]
"""


def _make_wrapper(tmp_path: Path) -> Path:
    wrapper = tmp_path / "wrapper.yml"
    wrapper.write_text(
        "---\n"
        "- name: Test Slack + root-policy routing\n"
        "  hosts: localhost\n"
        "  connection: local\n"
        "  gather_facts: false\n"
        "  tasks:\n"
        + textwrap.indent(SECRETS_SENTINEL_TASKS, "    ")
        + textwrap.indent(SLACK_AND_ROOT_POLICY_TASKS, "    ")
    )
    return wrapper


def _layout(tmp_path: Path, host: str, secrets_body: str | None) -> Path:
    root = tmp_path / "site"
    deploy = root / "deploy" / host
    deploy.mkdir(parents=True)
    if secrets_body is not None:
        (deploy / "secrets.yml").write_text(secrets_body)
    return root


def _run(
    wrapper: Path,
    root: Path,
    host: str,
    extra_vars: dict[str, object],
    tags: str | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        "ansible-playbook",
        "-i",
        f"{host},",
        str(wrapper),
        "-e",
        f"inventory_hostname={host}",
        "-e",
        f"ops_secrets_root={root}",
        "-e",
        "grafana_alert_slack_username=drayve",
    ]
    if extra_vars:
        cmd.extend(["-e", json.dumps(extra_vars)])
    if tags:
        cmd.extend(["--tags", tags])
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


@pytest.fixture(scope="module")
def ansible_available() -> None:
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not on PATH")


# ---- assert: grafana_alert_slack_channel required when Slack gate is active ----


def test_slack_enabled_without_channel_fails_fast(ansible_available, tmp_path):
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="grafana_slack_token: xoxb-test\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={
            "_mon_grafana": True,
            "drayve_deploy_dir": str(deploy_dir),
            "grafana_alert_slack_channel": "",
        },
        tags="secrets,monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0, combined
    assert "grafana_alert_slack_channel is empty" in combined, combined
    assert not (deploy_dir / "alerting" / "contact-points-slack-critical.yaml").exists()


def test_slack_enabled_with_channel_deploys_contact_point(ansible_available, tmp_path):
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="grafana_slack_token: xoxb-test\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={
            "_mon_grafana": True,
            "drayve_deploy_dir": str(deploy_dir),
            "grafana_alert_slack_channel": "#alerts",
        },
        tags="secrets,monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    content = (deploy_dir / "alerting" / "contact-points-slack-critical.yaml").read_text()
    assert "#alerts" in content
    assert "type: slack" in content


def test_slack_disabled_by_default_no_contact_point_file(ansible_available, tmp_path):
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body=None)
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={"_mon_grafana": True, "drayve_deploy_dir": str(deploy_dir)},
        tags="monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert not (deploy_dir / "alerting" / "contact-points-slack-critical.yaml").exists()


# ---- cross-tag delete guard covers the Slack contact point ----


def test_monitoring_only_tag_fires_guard_instead_of_deleting_slack_contact_point(
    ansible_available, tmp_path
):
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="lldap_jwt_secret: x\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    (deploy_dir / "alerting" / "contact-points-slack-critical.yaml").write_text("apiVersion: 1\n")
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={"_mon_grafana": True, "drayve_deploy_dir": str(deploy_dir)},
        tags="monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0, combined
    assert "Secrets not loaded" in combined, combined
    assert (deploy_dir / "alerting" / "contact-points-slack-critical.yaml").exists()


def test_secrets_plus_monitoring_tags_with_slack_unset_deletes_contact_point_as_designed(
    ansible_available, tmp_path
):
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="lldap_jwt_secret: x\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    (deploy_dir / "alerting" / "contact-points-slack-critical.yaml").write_text("apiVersion: 1\n")
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={"_mon_grafana": True, "drayve_deploy_dir": str(deploy_dir)},
        tags="secrets,monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert not (deploy_dir / "alerting" / "contact-points-slack-critical.yaml").exists()


# ---- Root policy (policies.yaml): deploy gate + receiver/routing logic ----


def test_root_policy_not_deployed_when_neither_smtp_nor_slack_set(ansible_available, tmp_path):
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body=None)
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={"_mon_grafana": True, "drayve_deploy_dir": str(deploy_dir)},
        tags="monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert not (deploy_dir / "alerting" / "policies.yaml").exists()


def test_root_policy_receiver_is_smtp_email_when_smtp_set(ansible_available, tmp_path):
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="grafana_smtp_host: smtp.example.com\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={"_mon_grafana": True, "drayve_deploy_dir": str(deploy_dir)},
        tags="secrets,monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    doc = yaml.safe_load((deploy_dir / "alerting" / "policies.yaml").read_text())
    assert doc["policies"][0]["receiver"] == "grafana-smtp-email"
    assert "routes" not in doc["policies"][0]


def test_root_policy_receiver_is_slack_default_when_only_slack_set(ansible_available, tmp_path):
    """Without SMTP the root receiver is our own Slack contact point, not a
    Grafana built-in whose name depends on the Grafana version."""
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="grafana_slack_token: xoxb-test\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={
            "_mon_grafana": True,
            "drayve_deploy_dir": str(deploy_dir),
            "grafana_alert_slack_channel": "#alerts",
        },
        tags="secrets,monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    doc = yaml.safe_load((deploy_dir / "alerting" / "policies.yaml").read_text())
    assert doc["policies"][0]["receiver"] == "slack-default"


def test_root_policy_includes_slack_critical_route_with_continue_true_when_slack_set(
    ansible_available, tmp_path
):
    wrapper = _make_wrapper(tmp_path)
    root = _layout(
        tmp_path,
        "myhost",
        secrets_body="grafana_smtp_host: smtp.example.com\ngrafana_slack_token: xoxb-test\n",
    )
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={
            "_mon_grafana": True,
            "drayve_deploy_dir": str(deploy_dir),
            "grafana_alert_slack_channel": "#alerts",
        },
        tags="secrets,monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    doc = yaml.safe_load((deploy_dir / "alerting" / "policies.yaml").read_text())
    root_policy = doc["policies"][0]
    assert root_policy["receiver"] == "grafana-smtp-email"
    routes = root_policy["routes"]
    assert routes[0]["receiver"] == "slack-critical"
    assert routes[0]["continue"] is True
    assert routes[0]["matchers"] == ["severity = critical"]


def test_root_policy_has_no_slack_route_when_only_smtp_set(ansible_available, tmp_path):
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="grafana_smtp_host: smtp.example.com\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={"_mon_grafana": True, "drayve_deploy_dir": str(deploy_dir)},
        tags="secrets,monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    doc = yaml.safe_load((deploy_dir / "alerting" / "policies.yaml").read_text())
    assert "routes" not in doc["policies"][0]


# ---- guard + refined removal for policies.yaml ----


def test_monitoring_only_tag_fires_guard_instead_of_deleting_root_policy(ansible_available, tmp_path):
    """Repro: --tags monitoring (no secrets) must not delete
    an existing, correctly deployed SMTP/Slack root policy."""
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="lldap_jwt_secret: x\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    (deploy_dir / "alerting" / "policies.yaml").write_text("apiVersion: 1\n")
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={"_mon_grafana": True, "drayve_deploy_dir": str(deploy_dir)},
        tags="monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode != 0, combined
    assert "Secrets not loaded" in combined, combined
    assert (deploy_dir / "alerting" / "policies.yaml").exists()


def test_secrets_plus_monitoring_with_smtp_and_slack_unset_deletes_root_policy_as_designed(
    ansible_available, tmp_path
):
    """Legitimate case: secrets loaded, host never configured SMTP or Slack
    — deletion is correct and must not be
    blocked by the guard."""
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="lldap_jwt_secret: x\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    (deploy_dir / "alerting" / "policies.yaml").write_text("apiVersion: 1\n")
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={"_mon_grafana": True, "drayve_deploy_dir": str(deploy_dir)},
        tags="secrets,monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert not (deploy_dir / "alerting" / "policies.yaml").exists()


def test_root_policy_survives_when_only_slack_disabled_but_smtp_still_configured(
    ansible_available, tmp_path
):
    """Refined removal condition: the removal task must not delete
    policies.yaml just because Slack got disabled — SMTP still owns the file.
    Simulates a host that previously configured SMTP+Slack and now dropped
    Slack again."""
    wrapper = _make_wrapper(tmp_path)
    root = _layout(tmp_path, "myhost", secrets_body="grafana_smtp_host: smtp.example.com\n")
    deploy_dir = tmp_path / "deploy_dir"
    (deploy_dir / "alerting").mkdir(parents=True)
    (deploy_dir / "alerting" / "policies.yaml").write_text("apiVersion: 1\npolicies: []\n")
    result = _run(
        wrapper,
        root,
        "myhost",
        extra_vars={"_mon_grafana": True, "drayve_deploy_dir": str(deploy_dir)},
        tags="secrets,monitoring",
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    doc = yaml.safe_load((deploy_dir / "alerting" / "policies.yaml").read_text())
    assert doc["policies"][0]["receiver"] == "grafana-smtp-email"
    assert "routes" not in doc["policies"][0]


# ============================================================
# 5. Real tasks/main.yml: every routed receiver has to be defined
# ============================================================


def _render_real_alerting_files(tmp_path: Path, *, smtp: bool, slack: bool) -> dict[str, dict]:
    """Run the `alerting` tasks of the real role file, return the parsed output files.

    Only owner/group are dropped (the drayve user does not exist here).
    """
    tasks = [t for t in yaml.safe_load(TASKS_FILE.read_text()) if "alerting" in t.get("tags", [])]
    assert tasks, "no alerting tasks found in the real task file"
    for task in tasks:
        task.get("ansible.builtin.copy", {}).pop("owner", None)
        task.get("ansible.builtin.copy", {}).pop("group", None)
    playbook = tmp_path / "real.yml"
    playbook.write_text(
        yaml.safe_dump(
            [{"hosts": "all", "connection": "local", "gather_facts": False, "tasks": tasks}],
            sort_keys=False,
        )
    )
    alerting = tmp_path / "stack" / "monitoring" / "grafana" / "provisioning" / "alerting"
    alerting.mkdir(parents=True)
    result = _run(
        playbook,
        _layout(tmp_path, "myhost", secrets_body=None),
        "myhost",
        extra_vars={
            "_mon_grafana": True,
            "drayve_deploy_dir": str(tmp_path / "stack"),
            "grafana_smtp_host": "smtp.example.com" if smtp else "",
            "grafana_alert_email_to": "ops@example.com" if smtp else "",
            "grafana_slack_token": "dummy-token" if slack else "",
            "grafana_alert_slack_channel": "#alerts" if slack else "",
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return {f.name: yaml.safe_load(f.read_text()) for f in alerting.glob("*.yaml")}


def _routed_receivers(policy: dict) -> set[str]:
    names = {policy["receiver"]} if "receiver" in policy else set()
    for route in policy.get("routes", []):
        names |= _routed_receivers(route)
    return names


@pytest.mark.parametrize(
    ("smtp", "slack", "root", "defined"),
    [
        (False, False, None, set()),
        (True, False, "grafana-smtp-email", {"grafana-smtp-email"}),
        (False, True, "slack-default", {"slack-critical", "slack-default"}),
        (True, True, "grafana-smtp-email", {"grafana-smtp-email", "slack-critical"}),
    ],
    ids=["none", "smtp", "slack", "smtp+slack"],
)
def test_real_tasks_every_routed_receiver_is_defined(
    ansible_available, tmp_path, smtp, slack, root, defined
):
    files = _render_real_alerting_files(tmp_path, smtp=smtp, slack=slack)
    contact_points = {
        cp["name"]: cp
        for name, doc in files.items()
        if name.startswith("contact-points")
        for cp in doc["contactPoints"]
    }
    policies = files.get("policies.yaml", {}).get("policies", [])
    for policy in policies:
        for receiver in sorted(_routed_receivers(policy)):
            assert receiver in contact_points, (
                f"receiver '{receiver}' is not defined in any contact-point file "
                f"(defined: {sorted(contact_points)})"
            )
    assert [p["receiver"] for p in policies] == ([root] if root else [])
    assert set(contact_points) == defined


def test_real_tasks_slack_default_matches_slack_critical_except_title(ansible_available, tmp_path):
    files = _render_real_alerting_files(tmp_path, smtp=False, slack=True)
    critical, default = files["contact-points-slack-critical.yaml"]["contactPoints"]
    crit_receiver, default_receiver = critical["receivers"][0], default["receivers"][0]
    assert crit_receiver.pop("uid") == "slack-critical-1"
    assert default_receiver.pop("uid") == "slack-default-1"
    assert crit_receiver["settings"].pop("title").startswith("CRIT ")
    title = default_receiver["settings"].pop("title")
    assert "CRIT" not in title
    assert ".CommonLabels.severity" in title
    assert default_receiver == crit_receiver


# ============================================================
# 6. Molecule scenarios start a real Grafana with alert delivery on
# ============================================================


def _molecule_alerting_combinations() -> dict[tuple[bool, bool], list[str]]:
    """(smtp, slack) -> scenarios with a local Grafana (profile full)."""
    combos: dict[tuple[bool, bool], list[str]] = {}
    for path in sorted((REPO_ROOT / "molecule").glob("*/molecule.yml")):
        doc = yaml.safe_load(path.read_text())
        inventory = doc.get("provisioner", {}).get("inventory", {})
        group_vars = inventory.get("group_vars", {}).get("all", {})
        if group_vars.get("monitoring_profile") != "full":
            continue
        key = (bool(group_vars.get("grafana_smtp_host")), bool(group_vars.get("grafana_slack_token")))
        combos.setdefault(key, []).append(path.parent.name)
    return combos


@pytest.mark.parametrize(
    ("combo", "root"),
    [((False, True), "slack-default"), ((True, True), "grafana-smtp-email")],
    ids=["slack-without-smtp", "smtp+slack"],
)
def test_molecule_covers_alert_delivery_with_a_real_grafana(combo, root):
    scenarios = _molecule_alerting_combinations().get(combo, [])
    assert scenarios, f"no molecule scenario with a full profile sets (smtp, slack) = {combo}"
    for name in scenarios:
        tests = "".join(p.read_text() for p in (REPO_ROOT / "molecule" / name / "tests").glob("*.py"))
        for needle in ("/api/health", "RestartCount", "/api/v1/provisioning/policies", root):
            assert needle in tests, f"molecule/{name}/tests does not check {needle}"


# ============================================================
# Anchor tests against the real task file (not just the inlined copy above)
# ============================================================


def test_real_tasks_file_has_slack_assert_and_deploy_and_guard():
    text = TASKS_FILE.read_text()
    assert "Assert Grafana alert Slack channel is configured when Slack token is set" in text
    assert "Deploy Grafana alert contact point (Slack critical)" in text
    assert "Remove Grafana alert contact point (Slack critical) when Slack not configured" in text
    assert "grafana_alert_slack_contact_point" in text
    assert "_mon_alert_slack_contact_point_precheck" in text
    assert "grafana_slack_token | default('') | length == 0" in text


def test_real_tasks_file_has_root_policy_task_and_smtp_slack_gating():
    text = TASKS_FILE.read_text()
    assert "Deploy Grafana alert policy (root: SMTP email + Slack critical)" in text
    assert "grafana-smtp-email" in text
    assert "else 'slack-default' }}" in text
    assert "grafana_alert_root_policy" in text


def test_real_tasks_file_keeps_smtp_path_untouched():
    """Regression guard: the Slack feature + root-policy task must not have
    removed or renamed the SMTP tasks."""
    text = TASKS_FILE.read_text()
    assert "Deploy Grafana alert contact point (email via SMTP)" in text
    assert "Remove Grafana alert contact point (email) when SMTP not configured" in text
    assert "Remove Grafana alert policy when neither SMTP nor Slack is configured" in text
