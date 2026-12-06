"""Test helper: the ``drayve_hosts`` context the templates now read.

In a real run ``drayve_hosts`` is derived once in
``ansible/inventory/group_vars/all/vars.yml`` (see test_service_hosts.py, which
tests that derivation with real Ansible templating). Template tests that render
with a hand-built context mirror the *default* here instead of repeating
``<service>.<domain>`` in every file.
"""

from __future__ import annotations


def default_hosts(domain: str, services: dict | None = None) -> dict[str, str]:
    """Default names; ``landing`` honours the legacy ``services.landing.domain``."""
    landing = ((services or {}).get("landing") or {}).get("domain") or domain
    return {
        "auth": f"auth.{domain}",
        "grafana": f"grafana.{domain}",
        "traefik": f"traefik.{domain}",
        "ldap": f"ldap.{domain}",
        "landing": landing,
    }
