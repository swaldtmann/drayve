"""Grafana in authentik mode must not link OIDC logins to local users by e-mail.

Authentik e-mail addresses are unverified and editable by the user, so
``GF_AUTH_OAUTH_ALLOW_INSECURE_EMAIL_LOOKUP=true`` allows taking over an
existing Grafana account by setting a foreign e-mail (Eule review, 2026-12-08).
Grafana's default is false (login is matched via the OAuth identity).

Run: ``pytest tests/python/test_grafana_authentik_email_lookup.py``
"""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment
from hosts_ctx import default_hosts

COMPOSE_TEMPLATE = Path(__file__).resolve().parents[2] / "ansible" / "templates" / "docker-compose.yml.j2"


def _grafana_block(auth_provider: str) -> str:
    text = COMPOSE_TEMPLATE.read_text()
    start = text.index("{% if monitoring_services.grafana")
    end = text.index("{% if monitoring_services.loki")
    env = Environment(trim_blocks=True, keep_trailing_newline=True)
    env.filters["bool"] = lambda v: str(v).lower() in {"1", "true", "yes", "on"}
    return env.from_string(text[start:end]).render(
        monitoring_services={"grafana": True},
        grafana_image="grafana/grafana:x",
        mem_grafana="256m",
        drayve_domain="example.com",
        drayve_hosts=default_hosts("example.com"),
        auth_provider=auth_provider,
        crowdsec_enabled=False,
        traefik_certresolver="letsencrypt",
    )


def test_authentik_mode_has_no_insecure_email_lookup():
    out = _grafana_block("authentik")
    assert "GF_AUTH_GENERIC_OAUTH_ENABLED=true" in out  # sanity: authentik OIDC block rendered
    assert "ALLOW_INSECURE_EMAIL_LOOKUP=true" not in out
