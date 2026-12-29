"""Regression test: the bouncer-watchdog systemd unit templates must keep
`Description=` and `Documentation=` on separate lines.

The timer template once had both glued together on one line
(`Description=... TimerDocumentation=...`), which systemd reads as a single
Description and silently drops the Documentation directive.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from hosts_ctx import default_hosts

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = REPO_ROOT / "ansible" / "roles" / "traefik" / "templates"

UNIT_TEMPLATES = ["bouncer-watchdog.service.j2", "bouncer-watchdog.timer.j2"]


@pytest.mark.parametrize("name", UNIT_TEMPLATES)
def test_description_and_documentation_on_separate_lines(name: str) -> None:
    lines = (TEMPLATES / name).read_text(encoding="utf-8").splitlines()

    desc = [ln for ln in lines if ln.startswith("Description=")]
    doc = [ln for ln in lines if ln.startswith("Documentation=")]

    assert len(desc) == 1, f"{name}: expected exactly one Description= line"
    assert len(doc) == 1, f"{name}: expected a Documentation= line at line start"
    assert "Documentation=" not in desc[0], (
        f"{name}: Documentation= is glued onto the Description= line"
    )


def test_service_unit_sets_resolve_ip_from_role_variable() -> None:
    text = (TEMPLATES / "bouncer-watchdog.service.j2").read_text(encoding="utf-8")
    assert "Environment=RESOLVE_IP={{ bouncer_watchdog_resolve_ip }}" in text


def _rendered_unit_url(**ctx: object) -> str:
    """Render the real defaults + service unit the way the traefik role sees them.

    The traefik role runs BEFORE the deploy role (playbooks/deploy.yml), so the
    deploy role's `landing_domain` fact does not exist yet. Only group_vars
    (`landing_domain: ""`) and stack.yaml (`services.landing.domain`) are known.
    """
    import jinja2
    import yaml

    defaults = yaml.safe_load(
        (TEMPLATES.parent / "defaults" / "main.yml").read_text(encoding="utf-8")
    )
    jenv = jinja2.Environment(undefined=jinja2.StrictUndefined)
    context = {"drayve_domain": "example.org", **ctx}
    context["drayve_hosts"] = default_hosts("example.org", ctx.get("services"))
    context["bouncer_watchdog_check_url"] = jenv.from_string(
        defaults["bouncer_watchdog_check_url"]
    ).render(context)
    context.update(
        bouncer_watchdog_resolve_ip="127.0.0.1",
        bouncer_watchdog_threshold_seconds=60,
        bouncer_watchdog_curl_timeout=10,
        drayve_deploy_dir="/opt/drayve/deploy/stack",
    )
    unit = jenv.from_string(
        (TEMPLATES / "bouncer-watchdog.service.j2").read_text(encoding="utf-8")
    ).render(context)
    lines = [ln for ln in unit.splitlines() if ln.startswith("Environment=URL=")]
    assert len(lines) == 1
    return lines[0].removeprefix("Environment=URL=")


def test_probe_url_uses_stack_landing_domain() -> None:
    url = _rendered_unit_url(
        landing_domain="", services={"landing": {"domain": "dash.example.org"}}
    )
    assert url == "https://dash.example.org/"


def test_probe_url_uses_landing_domain_var() -> None:
    assert _rendered_unit_url(landing_domain="dash.example.org") == (
        "https://dash.example.org/"
    )


def test_probe_url_falls_back_to_drayve_domain() -> None:
    assert _rendered_unit_url() == "https://example.org/"
    assert _rendered_unit_url(landing_domain="", services={}) == "https://example.org/"


# ---- RESOLVE_IP follows traefik_bind_address ----


def _ansible_rendered_unit(tmp_path: Path, **extra_vars: object) -> str:
    """Render the service unit with the real role defaults through Ansible.

    Role defaults come in via vars_files, overrides via -e (higher precedence),
    so "variable not set" and "variable set to an empty string" stay distinct.
    """
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not on PATH")
    out = tmp_path / "unit"
    playbook = [
        {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars_files": [str(TEMPLATES.parent / "defaults" / "main.yml")],
            "tasks": [
                {
                    "ansible.builtin.template": {
                        "src": str(TEMPLATES / "bouncer-watchdog.service.j2"),
                        "dest": str(out),
                    }
                }
            ],
        }
    ]
    wrapper = tmp_path / "wrapper.yml"
    wrapper.write_text(json.dumps(playbook), encoding="utf-8")
    vars_file = tmp_path / "vars.json"
    vars_file.write_text(
        json.dumps(
            {
                "bouncer_watchdog_check_url": "https://example.org/",
                "drayve_deploy_dir": "/opt/drayve/deploy/stack",
                **extra_vars,
            }
        ),
        encoding="utf-8",
    )
    r = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(wrapper), "-e", f"@{vars_file}"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    return out.read_text(encoding="utf-8")


def _resolve_ip_line(unit: str) -> str:
    lines = [ln for ln in unit.splitlines() if ln.startswith("Environment=RESOLVE_IP=")]
    assert len(lines) == 1, unit
    return lines[0]


def test_default_unit_is_unchanged(tmp_path: Path) -> None:
    assert _ansible_rendered_unit(tmp_path) == """\
[Unit]
Description=Drayve Bouncer-Watchdog — Self-Heal CrowdSec-Plugin
Documentation=https://github.com/swaldtmann/drayve
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
Environment=URL=https://example.org/
Environment=RESOLVE_IP=127.0.0.1
Environment=THRESHOLD=60
Environment=TIMEOUT=10
Environment=STACK_DIR=/opt/drayve/deploy/stack
Environment=FAIL_FILE=/var/run/drayve-bouncer-watchdog.fail
ExecStart=/usr/local/sbin/drayve-bouncer-watchdog
Nice=5
ProtectSystem=strict
ReadWritePaths=/var/run /opt/drayve/deploy/stack
ProtectHome=true
PrivateTmp=true
NoNewPrivileges=true
"""


@pytest.mark.parametrize(
    ("bind", "expected"),
    [
        ("", "127.0.0.1"),
        ("192.0.2.10", "192.0.2.10"),
        ("[2001:db8::10]", "[2001:db8::10]"),
        # Wildcards are listen addresses, not probe targets.
        ("0.0.0.0", "127.0.0.1"),
        ("[::]", "[::1]"),
    ],
)
def test_resolve_ip_follows_bind_address(tmp_path: Path, bind: str, expected: str) -> None:
    unit = _ansible_rendered_unit(tmp_path, traefik_bind_address=bind)
    assert _resolve_ip_line(unit) == f"Environment=RESOLVE_IP={expected}"


@pytest.mark.parametrize("explicit", ["", "127.0.0.1", "192.0.2.20"])
def test_explicit_resolve_ip_wins_over_bind_address(tmp_path: Path, explicit: str) -> None:
    unit = _ansible_rendered_unit(
        tmp_path, traefik_bind_address="192.0.2.10", bouncer_watchdog_resolve_ip=explicit
    )
    assert _resolve_ip_line(unit) == f"Environment=RESOLVE_IP={explicit}"
