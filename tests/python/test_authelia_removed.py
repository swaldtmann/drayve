"""auth.provider=authelia / authelia_remote were removed: refuse them with a clear message.

Both entry points share one implementation (``drayve_auth.check_auth``):
``make validate`` (scripts/validate-stack.py) and the Ansible preflight.

Run: ``pytest tests/python/test_authelia_removed.py``
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validator = _load(REPO_ROOT / "scripts" / "validate-stack.py", "validate_stack")
drayve_auth = _load(
    REPO_ROOT / "ansible" / "playbooks" / "filter_plugins" / "drayve_auth.py", "drayve_auth"
)


def _config(provider: str) -> dict:
    return {
        "drayve_version": "0.1.0",
        "stack": {"name": "x", "domain": "example.com", "acme_email": "ops@example.org"},
        "auth": {"provider": provider},
    }


@pytest.mark.parametrize("provider", ["authelia", "authelia_remote"])
def test_validate_rejects_removed_provider_with_migration_hint(provider):
    errors, _ = validator.validate(_config(provider))
    hits = [e for e in errors if "was removed" in e]
    assert hits, errors
    assert provider in hits[0]
    assert "authentik" in hits[0]


@pytest.mark.parametrize("provider", ["authelia", "authelia_remote"])
def test_preflight_check_rejects_removed_provider(provider):
    errors, _ = drayve_auth.check_auth({"provider": provider})
    assert any("was removed" in e and "authentik" in e for e in errors), errors


@pytest.mark.parametrize("provider", ["basic", "none", "authentik", "authentik_remote"])
def test_remaining_providers_not_flagged_as_removed(provider):
    errors, _ = drayve_auth.check_auth({"provider": provider})
    assert not any("was removed" in e for e in errors), errors


def test_no_example_stack_uses_a_removed_provider():
    import subprocess
    import sys

    for path in sorted((REPO_ROOT / "examples").glob("stack-*.yaml")):
        r = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "validate-stack.py"), str(path)],
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0, f"{path.name}: {r.stdout}{r.stderr}"
