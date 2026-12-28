"""``auth.ldap.password_writeback``: write password changes in Authentik back to the LDAP server.

The bootstrap PATCHes the LDAP source on every deploy. With a hard-coded
``sync_users_password: False`` a switch set by hand was turned off by the next deploy, and the old
LDAP password kept working after a password change. The value now comes from ``stack.yaml``.

Run: ``pytest tests/python/test_authentik_ldap_password_writeback.py``
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml
from test_authentik_389ds import FakeAPI, _source_post, load  # noqa: F401  (load is a fixture)

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE = REPO_ROOT / "ansible" / "roles" / "authentik"
SCHEMA = REPO_ROOT / "config" / "stack.schema.yaml"
ROLE_VAR = "authentik_ldap_password_writeback"

LDAP = {"host": "ldap.example.test", "base_dn": "dc=example,dc=test", "bind_dn": "uid=bind,dc=example,dc=test"}


def _module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


validator = _module(REPO_ROOT / "scripts" / "validate-stack.py", "validate_stack_writeback")
drayve_auth = _module(
    REPO_ROOT / "ansible" / "playbooks" / "filter_plugins" / "drayve_auth.py", "drayve_auth_writeback"
)


class ExistingSourceAPI(FakeAPI):
    """The source is already there, as on every deploy after the first."""

    def get(self, path):
        if path.startswith("/sources/ldap/"):
            return {"results": [{"pk": "src-1", "slug": "drayve-ldap", "sync_users_password": True}]}
        return super().get(path)


@pytest.fixture
def role_vars(ansible_jinja_env):
    """stack.yaml auth.ldap -> role variable, through the real role default."""
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())

    def _vars(**ldap):
        expr = defaults.get(ROLE_VAR)
        if expr is None:
            return {}
        rendered = ansible_jinja_env(ROLE / "templates").from_string(expr).render(auth={"ldap": {**LDAP, **ldap}})
        return {ROLE_VAR: rendered}

    return _vars


@pytest.mark.parametrize("ldap, expected", [
    ({"password_writeback": True}, True),
    ({"password_writeback": False}, False),
    ({}, False),
])
def test_bootstrap_sends_the_configured_value(load, role_vars, ldap, expected):  # noqa: F811
    b = load(**role_vars(**ldap))

    fresh = FakeAPI()
    b.ensure_ldap_source(fresh, "pw")
    assert _source_post(fresh)["sync_users_password"] is expected

    existing = ExistingSourceAPI()
    b.ensure_ldap_source(existing, "pw")
    sent = next(d for p, d in existing.patches if p == "/sources/ldap/drayve-ldap/")
    assert sent["sync_users_password"] is expected


def _config(ldap):
    return {
        "drayve_version": "0.1.0",
        "stack": {"name": "example", "domain": "example.org", "acme_email": "ops@example.org"},
        "provider": {"type": "manual"},
        "auth": {"provider": "authentik", "admin_group": "infra-admins", "ldap": ldap},
    }


@pytest.mark.parametrize("value", ["true", "yes", 1, 0, None, [], {}])
def test_non_boolean_is_refused_by_validate_stack_and_preflight(value):
    cfg = _config({**LDAP, "password_writeback": value})
    for errors in (validator.validate(cfg)[0], drayve_auth.check_auth(cfg["auth"])[0]):
        hits = [e for e in errors if "auth.ldap.password_writeback must be a boolean" in e]
        assert len(hits) == 1, errors


@pytest.mark.parametrize("ldap", [LDAP, {**LDAP, "password_writeback": True}, {**LDAP, "password_writeback": False}])
def test_boolean_or_absent_is_accepted(ldap):
    cfg = _config(ldap)
    assert validator.validate(cfg)[0] == []
    assert drayve_auth.check_auth(cfg["auth"])[0] == []


def test_schema_documents_the_key_with_default_false():
    props = yaml.safe_load(SCHEMA.read_text())["properties"]["auth"]["properties"]["ldap"]["properties"]
    assert props["password_writeback"]["type"] == "boolean"
    assert props["password_writeback"]["default"] is False
