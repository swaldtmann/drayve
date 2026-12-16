"""A new site must not get Grafana/Prometheus/Loki without asking for it.

The default monitoring profile is `none`; `full` and `light` are opt-in via
`monitoring.profile` in stack.yaml.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _load(rel):
    return yaml.safe_load((ROOT / rel).read_text())


def test_role_default_is_none():
    assert _load("ansible/roles/monitoring/defaults/main.yml")["monitoring_profile"] == "none"


def test_group_vars_default_is_none():
    assert _load("ansible/inventory/group_vars/all/vars.yml")["monitoring_profile"] == "none"


def test_schema_default_is_none():
    schema = _load("config/stack.schema.yaml")
    assert schema["properties"]["monitoring"]["properties"]["profile"]["default"] == "none"


def test_new_site_templates_do_not_enable_monitoring():
    # `make init` copies stack-minimal.yaml; _example is the documented full template.
    for rel in ("examples/stack-minimal.yaml", "deploy/_example/stack.yaml"):
        assert _load(rel)["monitoring"]["profile"] == "none", rel


def test_no_role_falls_back_to_full():
    pattern = re.compile(r"monitoring_profile\)\s*\|\s*default\('(\w+)'\)")
    found = {}
    for path in (ROOT / "ansible/roles").rglob("tasks/*.yml"):
        for value in pattern.findall(path.read_text()):
            found[str(path.relative_to(ROOT))] = value
    assert len(found) == 2, found
    assert set(found.values()) == {"none"}, found
