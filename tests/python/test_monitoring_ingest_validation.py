"""stack.yaml validation for the monitoring centre / log sender options.

Half-finished configurations must be refused by `scripts/validate-stack.py`
before a deploy: ingest without a host, a malformed host / entrypoint, ingest
without a local Loki, an ingest host that collides with a built-in service host,
a malformed WAL age, retention or extra_hosts entry. The login secret
(`monitoring_loki_ingest_users`) lives in secrets.yml and is asserted by the
monitoring role at deploy time (see test_monitoring_central_ingest.py).
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE = REPO_ROOT / "ansible" / "roles" / "monitoring"


def _load_validator():
    spec = importlib.util.spec_from_file_location(
        "validate_stack_mon", REPO_ROOT / "scripts" / "validate-stack.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validator = _load_validator()


def _cfg(**extra):
    cfg = {
        "drayve_version": "0.1.0",
        "stack": {"name": "centre", "domain": "centre.example.org", "acme_email": "ops@example.org"},
        "monitoring": {"profile": "full"},
    }
    cfg.update(extra)
    return cfg


def _errors(cfg):
    errors, _ = validator.validate(cfg)
    return errors


def _ingest(**extra):
    base = {
        "monitoring_loki_ingest_enabled": True,
        "monitoring_loki_ingest_host": "loki-in.example.org",
    }
    base.update(extra)
    return _cfg(**base)


def test_complete_ingest_config_is_valid():
    assert _errors(_ingest()) == []


def test_ingest_without_host_is_refused():
    cfg = _cfg(monitoring_loki_ingest_enabled=True)
    assert any("monitoring_loki_ingest_host" in e for e in _errors(cfg))


@pytest.mark.parametrize(
    "host", ["", "loki", "Loki-In.Example.org", "https://loki-in.example.org", "loki-in.example.org/x"]
)
def test_ingest_with_malformed_host_is_refused(host):
    assert any("monitoring_loki_ingest_host" in e for e in _errors(_ingest(monitoring_loki_ingest_host=host)))


def test_ingest_disabled_needs_no_host():
    assert _errors(_cfg(monitoring_loki_ingest_enabled=False)) == []


@pytest.mark.parametrize("value", ["yes", "true", 1, None])
def test_ingest_enabled_must_be_a_boolean(value):
    assert any("monitoring_loki_ingest_enabled" in e for e in _errors(_ingest(monitoring_loki_ingest_enabled=value)))


@pytest.mark.parametrize("monitoring", [{"profile": "light"}, {"profile": "none"}, {"profile": "full", "loki": False}])
def test_ingest_without_local_loki_is_refused(monitoring):
    cfg = _ingest(monitoring=monitoring)
    assert any("Loki" in e and "ingest" in e for e in _errors(cfg))


def test_ingest_with_loki_override_on_a_light_profile_is_valid():
    assert _errors(_ingest(monitoring={"profile": "light", "loki": True})) == []


@pytest.mark.parametrize("host", ["auth.centre.example.org", "grafana.centre.example.org", "centre.example.org"])
def test_ingest_host_must_not_collide_with_a_builtin_service_host(host):
    assert any("collides" in e for e in _errors(_ingest(monitoring_loki_ingest_host=host)))


def test_ingest_host_must_not_collide_with_an_overridden_service_host():
    cfg = _ingest(hosts={"grafana": "graf.example.org"}, monitoring_loki_ingest_host="graf.example.org")
    assert any("collides" in e for e in _errors(cfg))


@pytest.mark.parametrize("entrypoint", ["Web Secure", "websecure;x", "", "a,,b"])
def test_ingest_with_malformed_entrypoint_is_refused(entrypoint):
    assert any("entrypoint" in e for e in _errors(_ingest(monitoring_loki_ingest_entrypoint=entrypoint)))


@pytest.mark.parametrize("entrypoint", ["websecure", "tunnel", "websecure,tunnel"])
def test_ingest_entrypoint_accepts_names_and_lists(entrypoint):
    assert _errors(_ingest(monitoring_loki_ingest_entrypoint=entrypoint)) == []


@pytest.mark.parametrize("allow", ["10.0.0.0/8", ["not-an-ip"], ["10.0.0.0/33"], [5]])
def test_ingest_allowlist_must_be_a_list_of_ips_or_cidrs(allow):
    assert any("allowlist" in e for e in _errors(_ingest(monitoring_loki_ingest_allowlist=allow)))


def test_ingest_allowlist_accepts_cidrs_and_addresses():
    cfg = _ingest(monitoring_loki_ingest_allowlist=["10.8.0.0/24", "192.0.2.7", "2001:db8::/32"])
    assert _errors(cfg) == []


@pytest.mark.parametrize("age", ["48", "2d", "h", "-1h", "48 h", 48])
def test_wal_age_malformed_is_refused(age):
    assert any("monitoring_loki_wal_max_age" in e for e in _errors(_cfg(monitoring_loki_wal_max_age=age)))


@pytest.mark.parametrize("age", ["", "30m", "48h"])
def test_wal_age_valid_is_accepted(age):
    assert _errors(_cfg(monitoring_loki_wal_max_age=age)) == []


@pytest.mark.parametrize("period", ["14", "forever", "-5d", "", 336, "336 h"])
def test_retention_malformed_is_refused(period):
    assert any(
        "monitoring_loki_retention_period" in e for e in _errors(_cfg(monitoring_loki_retention_period=period))
    )


@pytest.mark.parametrize("period", ["336h", "14d", "2w"])
def test_retention_14_days_is_settable_from_stack_yaml(period):
    assert _errors(_cfg(monitoring_loki_retention_period=period)) == []


@pytest.mark.parametrize("hosts", ["loki:10.0.0.1", ["loki"], ["loki:999.1.1.1"], ["Loki:10.0.0.1"], [1]])
def test_alloy_extra_hosts_malformed_is_refused(hosts):
    assert any("monitoring_alloy_extra_hosts" in e for e in _errors(_cfg(monitoring_alloy_extra_hosts=hosts)))


def test_alloy_extra_hosts_valid_is_accepted():
    assert _errors(_cfg(monitoring_alloy_extra_hosts=["loki-in.example.org:10.8.0.1"])) == []


# ---- schema and role carry the retention key too ------------------------------


def test_schema_documents_retention_and_limits():
    props = yaml.safe_load((REPO_ROOT / "config" / "stack.schema.yaml").read_text())["properties"]
    assert re.compile(props["monitoring_loki_retention_period"]["pattern"]).match("336h")
    assert not re.compile(props["monitoring_loki_retention_period"]["pattern"]).match("forever")


def test_role_asserts_retention_period_when_loki_runs():
    tasks = (ROLE / "tasks" / "main.yml").read_text()
    assert re.search(r"monitoring_loki_retention_period is match\(", tasks)


def test_docs_name_the_14_day_retention_example():
    doc = (REPO_ROOT / "docs" / "configuration.md").read_text()
    assert "monitoring_loki_retention_period" in doc
    assert "336h" in doc


# --- WAL age vs. Loki's reject_old_samples_max_age (default 168h, not set by drayve) ---


@pytest.mark.parametrize("age", ["169h", "336h", "10081m", "604801s"])
def test_wal_age_above_loki_reject_old_samples_is_refused(age):
    errors = [e for e in _errors(_cfg(monitoring_loki_wal_max_age=age)) if "monitoring_loki_wal_max_age" in e]
    assert errors
    assert age in errors[0] and "168h" in errors[0] and "reject_old_samples_max_age" in errors[0]


@pytest.mark.parametrize("age", ["168h", "10080m", "604800s", "48h"])
def test_wal_age_up_to_loki_limit_is_accepted(age):
    assert _errors(_cfg(monitoring_loki_wal_max_age=age)) == []
