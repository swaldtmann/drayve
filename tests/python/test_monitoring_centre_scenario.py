"""The ``monitoring-centre`` Molecule scenario is wired into the repo.

The scenario itself runs on the CI runner (real VM). These tests only check what
needs no VM: the files exist, the scenario is part of the release gate and the
single-run workflow, its ingest settings pass the role's own assertions, and the
throw-away login in molecule.yml matches the password in the test.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO = "monitoring-centre"
SCENARIO_DIR = REPO_ROOT / "molecule" / SCENARIO
WORKFLOWS = REPO_ROOT / ".gitea" / "workflows"


def _group_vars() -> dict:
    # Molecule turns "$$" into a literal "$" when it loads the file; mirror that here.
    cfg = yaml.safe_load((SCENARIO_DIR / "molecule.yml").read_text().replace("$$", "$"))
    return cfg["provisioner"]["inventory"]["group_vars"]["all"]


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def test_scenario_files_exist():
    for name in ("molecule.yml", "converge.yml", "tests/test_monitoring_centre.py"):
        assert (SCENARIO_DIR / name).is_file(), name


def test_scenario_is_in_exactly_one_matrix_group():
    include = _workflow("release-gate-matrix.yml")["jobs"]["molecule"]["strategy"]["matrix"]["include"]
    groups = [e["name"] for e in include if SCENARIO in e["group"].split()]
    assert len(groups) == 1, groups


def test_scenario_is_selectable_in_the_single_workflow():
    wf = _workflow("release-gate-single.yml")
    trigger = wf.get("on", wf.get(True))
    assert SCENARIO in trigger["workflow_dispatch"]["inputs"]["scenario"]["options"]


def test_every_scenario_dir_is_in_the_gate_and_the_single_workflow():
    """No scenario directory is forgotten in either workflow."""
    include = _workflow("release-gate-matrix.yml")["jobs"]["molecule"]["strategy"]["matrix"]["include"]
    in_matrix = {s for e in include for s in e["group"].split()}
    wf = _workflow("release-gate-single.yml")
    trigger = wf.get("on", wf.get(True))
    in_single = set(trigger["workflow_dispatch"]["inputs"]["scenario"]["options"])
    on_disk = {p.parent.name for p in (REPO_ROOT / "molecule").glob("*/molecule.yml")}
    assert on_disk == in_matrix == in_single


def test_ingest_settings_pass_the_roles_own_assertions():
    v = _group_vars()
    assert v["monitoring_loki_ingest_enabled"] is True
    assert re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+",
                        v["monitoring_loki_ingest_host"])
    users = v["monitoring_loki_ingest_users"]
    assert users and all(re.fullmatch(r"[A-Za-z0-9._-]+:\$(2[aby]|apr1)\$.+", u) for u in users)
    assert re.fullmatch(r"[0-9]+(h|d|w)", str(v["monitoring_loki_retention_period"]))
    assert re.fullmatch(r"[0-9]+(s|m|h)", str(v["monitoring_loki_wal_max_age"]))
    assert v["monitoring_loki"] is True


def test_login_hash_matches_the_password_in_the_test():
    bcrypt = pytest.importorskip("bcrypt")
    text = (SCENARIO_DIR / "tests" / "test_monitoring_centre.py").read_text()
    password = re.search(r'^PASSWORD = "([^"]+)"', text, re.M).group(1)
    user = re.search(r'^USER = "([^"]+)"', text, re.M).group(1)
    entry = next(u for u in _group_vars()["monitoring_loki_ingest_users"] if u.startswith(user + ":"))
    assert bcrypt.checkpw(password.encode(), entry.split(":", 1)[1].encode())


def test_plain_password_is_not_in_the_scenario_config():
    text = (SCENARIO_DIR / "tests" / "test_monitoring_centre.py").read_text()
    password = re.search(r'^PASSWORD = "([^"]+)"', text, re.M).group(1)
    for name in ("molecule.yml", "converge.yml"):
        assert password not in (SCENARIO_DIR / name).read_text(), name


def test_sender_target_does_not_exist_at_converge_time():
    """The WAL test needs the target down first; the test creates it later."""
    v = _group_vars()
    assert v["monitoring_loki_url"].startswith("http://wal-sink:3100/")
    assert "loki" not in v["monitoring_loki_url"].split("//")[1].split(":")[0]


def test_molecule_yml_escapes_dollar_signs():
    # Molecule expands $VAR / ${VAR} in molecule.yml; a literal "$" (bcrypt hash) must be "$$",
    # otherwise molecule aborts with "Invalid placeholder in string" before converge (run #232).
    text = (SCENARIO_DIR / "molecule.yml").read_text().replace("$$", "")
    bad = [m.start() for m in re.finditer(r"\$(?![{A-Za-z_])", text)]
    assert not bad, f"unescaped '$' in molecule.yml at offsets {bad[:5]}"
