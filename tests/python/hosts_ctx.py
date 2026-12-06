"""Test helper: the ``drayve_hosts`` context the templates read.

Tests that render a template with a hand-built context get ``drayve_hosts``
from the *real* derivation, ``ansible/vars/drayve_hosts.yml`` (rendered here
with plain Jinja2, the same expressions Ansible evaluates), not from a second
copy of the ``<service>.<domain>`` rule. That the derivation actually reaches
every play is covered separately by test_hosts_variable_path.py.
"""

from __future__ import annotations

from pathlib import Path

import jinja2
import yaml

HOSTS_FILE = Path(__file__).resolve().parents[2] / "ansible" / "vars" / "drayve_hosts.yml"


def default_hosts(domain: str, services: dict | None = None) -> dict[str, str]:
    """Resolve ``drayve_hosts`` for ``domain`` (and the legacy ``services``)."""
    raw = yaml.safe_load(HOSTS_FILE.read_text())["drayve_hosts"]
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    ctx = {"drayve_domain": domain, "services": services or {}}
    return {k: env.from_string(v).render(**ctx) for k, v in raw.items()}
