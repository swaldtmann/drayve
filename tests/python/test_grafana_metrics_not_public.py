"""Grafana ``/metrics`` must never be reachable from outside through Traefik.

Grafana serves Prometheus metrics unauthenticated on ``/metrics``. With
``auth_provider: authentik`` the Grafana router carries no forward-auth
middleware (OIDC login only), so ``/metrics`` was public (found live on a
production stack, 2026-12-08). The real ``docker-compose.yml.j2`` grafana block
is rendered; a dedicated higher-priority router must block ``/metrics`` in
every auth mode. Nothing in drayve scrapes Grafana over Traefik (Prometheus has
no grafana job), so blocking at the edge breaks no consumer.

Run: ``pytest tests/python/test_grafana_metrics_not_public.py``
"""

from __future__ import annotations

from pathlib import Path

import pytest
from jinja2 import Environment
from hosts_ctx import default_hosts

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_TEMPLATE = REPO_ROOT / "ansible" / "templates" / "docker-compose.yml.j2"


def _labels(auth_provider: str) -> dict[str, str]:
    text = COMPOSE_TEMPLATE.read_text()
    start = text.index("{% if monitoring_services.grafana")
    end = text.index("{% if monitoring_services.loki")
    env = Environment(trim_blocks=True, keep_trailing_newline=True)
    env.filters["bool"] = lambda v: str(v).lower() in {"1", "true", "yes", "on"}
    out = env.from_string(text[start:end]).render(
        monitoring_services={"grafana": True},
        grafana_image="grafana/grafana:x",
        mem_grafana="256m",
        drayve_domain="example.com",
        drayve_hosts=default_hosts("example.com"),
        auth_provider=auth_provider,
        crowdsec_enabled=False,
        traefik_certresolver="letsencrypt",
    )
    labels = {}
    for ln in out.splitlines():
        ln = ln.strip()
        if ln.startswith('- "traefik.'):
            k, _, v = ln[3:-1].partition("=")
            labels[k] = v
    return labels


@pytest.mark.parametrize("auth_provider", ["none", "basic", "authelia", "authentik"])
def test_metrics_router_blocks_outside_in_every_auth_mode(auth_provider: str):
    lb = _labels(auth_provider)
    p = "traefik.http.routers.grafana-metrics"
    assert lb[f"{p}.rule"] == "Host(`grafana.example.com`) && PathPrefix(`/metrics`)"
    assert lb[f"{p}.service"] == "grafana"
    assert lb[f"{p}.entrypoints"] == "websecure"
    assert int(lb[f"{p}.priority"]) > len(lb["traefik.http.routers.grafana.rule"])
    mw = lb[f"{p}.middlewares"]
    assert mw == "grafana-metrics-block"
    # Only loopback is allowed -> every external client gets 403.
    assert lb["traefik.http.middlewares.grafana-metrics-block.ipallowlist.sourcerange"] == "127.0.0.1/32"


def test_main_router_unchanged_by_metrics_block():
    assert "traefik.http.routers.grafana.middlewares" not in _labels("authentik")
    assert _labels("authelia")["traefik.http.routers.grafana.middlewares"] == "auth@file"
