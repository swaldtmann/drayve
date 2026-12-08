"""Per-registry pull-through hosts for non-Docker-Hub registries (ghcr.io).

``registry-mirrors`` in daemon.json only covers docker.io. For other registries
the docker role writes ``/etc/docker/certs.d/<registry>/hosts.toml`` (containerd
hosts format) when ``docker_registry_hosts`` is set. Docker Engine with the
containerd image store (default for fresh installs since Engine 29) reads that
directory (moby ``daemon/hosts.go``: ``hostconfig.HostDirFromRoot(registry.CertsDir())``);
the mirror is tried first, the origin is the fallback. Unset/empty = nothing
written = production behaviour unchanged.

The Molecule base config feeds the variable from the env variable
``DRAYVE_MOLECULE_GHCR_MIRROR`` (unset/empty = no entry).

Run: ``pytest tests/python/test_docker_registry_hosts.py``
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE = REPO_ROOT / "ansible" / "roles" / "docker"
BASE_CONFIG = REPO_ROOT / ".config" / "molecule" / "config.yml"
ENV_VAR = "DRAYVE_MOLECULE_GHCR_MIRROR"
GHCR_MIRROR = "http://10.250.0.1:5001"


def _tasks() -> list[dict]:
    return yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())


def _base_expression() -> str:
    cfg = yaml.safe_load(BASE_CONFIG.read_text())
    return cfg["provisioner"]["inventory"]["group_vars"]["all"]["docker_registry_hosts"]


def _render_hosts_var(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(ENV_VAR, value)

    def lookup(kind: str, name: str) -> str:
        assert kind == "ansible.builtin.env"
        return os.environ.get(name, "")

    env = NativeEnvironment(undefined=StrictUndefined)
    env.globals["lookup"] = lookup
    return env.from_string(_base_expression()).render()


def _render_toml(registry: str, mirror: str) -> str:
    e = Environment(loader=FileSystemLoader(str(ROLE / "templates")), undefined=StrictUndefined, trim_blocks=True)
    return e.get_template("registry-hosts.toml.j2").render(item={"key": registry, "value": mirror})


def test_default_is_empty():
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert defaults["docker_registry_hosts"] == {}


def test_template_is_valid_toml_with_mirror_and_origin_fallback():
    parsed = tomllib.loads(_render_toml("ghcr.io", GHCR_MIRROR))
    assert parsed["server"] == "https://ghcr.io"
    assert parsed["host"][GHCR_MIRROR]["capabilities"] == ["pull", "resolve"]


def test_tasks_write_hosts_toml_per_registry_only_when_set():
    names = [t.get("name") for t in _tasks()]
    assert "Create registry hosts directories" in names
    assert "Configure per-registry pull-through hosts" in names
    for t in _tasks():
        if t.get("name") == "Configure per-registry pull-through hosts":
            assert t["ansible.builtin.template"]["src"] == "registry-hosts.toml.j2"
            assert t["ansible.builtin.template"]["dest"] == "/etc/docker/certs.d/{{ item.key }}/hosts.toml"
            assert "docker_registry_hosts" in str(t["loop"])


@pytest.mark.parametrize("value", [None, ""])
def test_base_config_unset_means_no_entries(monkeypatch, value):
    assert _render_hosts_var(monkeypatch, value) == {}


def test_base_config_set_maps_ghcr(monkeypatch):
    assert _render_hosts_var(monkeypatch, GHCR_MIRROR) == {"ghcr.io": GHCR_MIRROR}


def test_scenarios_do_not_hardcode_registry_hosts():
    offenders = [
        p.name
        for p in sorted((REPO_ROOT / "molecule").glob("*/molecule.yml"))
        if "docker_registry_hosts" in p.read_text()
    ]
    assert offenders == []
