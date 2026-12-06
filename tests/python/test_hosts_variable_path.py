"""``drayve_hosts`` must be defined on the *real* variable path of every play.

The unit tests render templates with a context they build themselves, so they
cannot notice a play that never gets ``drayve_hosts`` (v0.13.0-rc1: every
Molecule scenario failed with "'drayve_hosts' is undefined" while pytest was
green). This test does not inject anything by hand: for each play that runs a
role or task reading ``drayve_hosts`` (production playbooks and every
``molecule/*/converge.yml``) it runs a probe play through ``ansible-playbook``
that keeps only what the real play brings to the variable path -- its
``vars_files`` and, for Molecule, the inventory group_vars Molecule would
generate (shared ``.config/molecule/config.yml`` merged with the scenario's
``molecule.yml``) -- and asserts ``drayve_hosts``.

Run: ``pytest tests/python/test_hosts_variable_path.py``
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAYBOOKS = sorted((REPO_ROOT / "ansible" / "playbooks").glob("*.yml"))
CONVERGES = sorted((REPO_ROOT / "molecule").glob("*/converge.yml"))
SHARED_CONFIG = REPO_ROOT / ".config" / "molecule" / "config.yml"

# Roles whose defaults/tasks/templates read drayve_hosts, plus the shared
# preflight task file that reads it from a play's own tasks.
CONSUMER_ROLES = {"traefik", "auth", "authentik", "monitoring", "deploy"}
CONSUMER_TASKS = "auth_preflight.yml"

DOMAIN = "probe.example.test"


def _role_names(play: dict) -> set[str]:
    return {r if isinstance(r, str) else r.get("role", "") for r in play.get("roles") or []}


def _needs_hosts(play: dict) -> bool:
    return bool(_role_names(play) & CONSUMER_ROLES) or CONSUMER_TASKS in yaml.safe_dump(play)


def _cases() -> list:
    cases = []
    for path in [*PLAYBOOKS, *CONVERGES]:
        for idx, play in enumerate(yaml.safe_load(path.read_text()) or []):
            if "import_playbook" in play or not _needs_hosts(play):
                continue
            rel = path.relative_to(REPO_ROOT)
            cases.append(pytest.param(path, play, id=f"{rel}[{idx}]"))
    return cases


def _molecule_group_vars(converge: Path) -> dict:
    """What Molecule writes to the inventory's group_vars/all for this scenario."""
    merged: dict = {}
    for src in (SHARED_CONFIG, converge.parent / "molecule.yml"):
        cfg = yaml.safe_load(src.read_text()) or {}
        merged.update((((cfg.get("provisioner") or {}).get("inventory") or {}).get("group_vars") or {}).get("all") or {})
    return merged


def test_every_scenario_is_covered():
    """Guard the guard: the probe must see all scenarios, not silently none."""
    covered = {c.values[0] for c in _cases()}
    assert set(CONVERGES) <= covered


@pytest.mark.parametrize("path,play", _cases())
def test_drayve_hosts_defined_on_real_path(path, play, tmp_path):
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not on PATH")
    is_molecule = path.name == "converge.yml"
    inv = tmp_path / "inventory"
    (inv / "group_vars").mkdir(parents=True)
    (inv / "hosts").write_text("localhost ansible_connection=local\n")
    group_vars = _molecule_group_vars(path) if is_molecule else {"drayve_domain": DOMAIN}
    (inv / "group_vars" / "all.yml").write_text(json.dumps(group_vars))
    domain = group_vars["drayve_domain"]

    vars_files = [
        str((path.parent / v).resolve()) for v in play.get("vars_files") or []
    ]
    probe = tmp_path / "probe.yml"
    probe.write_text(
        yaml.safe_dump(
            [{
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars_files": vars_files,
                "tasks": [{"ansible.builtin.debug": {"msg": "RESULT {{ drayve_hosts | to_json }}"}}],
            }]
        )
    )
    proc = subprocess.run(
        ["ansible-playbook", "-i", str(inv / "hosts"), str(probe)],
        capture_output=True, text=True, cwd=tmp_path,
    )
    out = proc.stdout.replace("\\", "")
    assert proc.returncode == 0, f"{path.relative_to(REPO_ROOT)}: drayve_hosts not defined\n{proc.stdout}{proc.stderr}"
    m = re.search(r"RESULT (\{.*?\})\"?\s*$", out, re.M)
    assert m, out
    hosts = json.loads(m.group(1))
    assert hosts["auth"] == f"auth.{domain}"
    assert hosts["landing"] == domain
