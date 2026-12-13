"""Wiring of the create-retry and the console-log capture (structure only).

The behaviour of the scripts is tested in tests/bats/gate-scenario-retry.bats.
Here: the workflow calls the retry wrapper (not `molecule test` directly), and
create.yml saves the VM console log + info on ANY create failure through the
diag script, with the path to that script resolving from the playbook dir.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CREATE = REPO_ROOT / ".config" / "molecule" / "default" / "create.yml"
MATRIX = REPO_ROOT / ".gitea" / "workflows" / "release-gate-matrix.yml"


def _flat(tasks):
    for t in tasks:
        yield t
        for k in ("block", "rescue", "always"):
            yield from _flat(t.get(k, []))


def _top_blocks():
    tasks = yaml.safe_load(CREATE.read_text())[0]["tasks"]
    return [t for t in tasks if "block" in t and "rescue" in t]


def test_matrix_runs_scenarios_through_the_retry_wrapper():
    wf = yaml.safe_load(MATRIX.read_text())
    runs = "\n".join(st.get("run", "") for st in wf["jobs"]["molecule"]["steps"])
    assert "scripts/molecule-gate-scenario.sh" in runs
    assert "molecule test -s" not in runs.replace("::group::molecule test -s", "")


def test_matrix_sets_diag_dir():
    wf = yaml.safe_load(MATRIX.read_text())
    assert wf["jobs"]["molecule"]["env"].get("DRAYVE_MOLECULE_DIAG_DIR")


def test_create_launch_and_waits_are_inside_a_block_with_diag_rescue():
    blocks = _top_blocks()
    assert blocks, "no top-level block+rescue in create.yml"
    outer = blocks[0]
    names = [t.get("name") for t in _flat(outer["block"])]
    for needed in ("Launch VM(s)", "Wait for cloud-init status", "Wait for SSH banner"):
        assert needed in names
    cmds = [
        t["ansible.builtin.command"]["argv"]
        for t in _flat(outer["rescue"])
        if "ansible.builtin.command" in t
    ]
    assert any("incus-collect-diag.sh" in str(a) for a in cmds)
    assert any("ansible.builtin.fail" in t for t in outer["rescue"]), "rescue must re-fail"


def test_diag_script_path_resolves_from_the_playbook_dir():
    outer = _top_blocks()[0]
    argv = next(
        t["ansible.builtin.command"]["argv"][0]
        for t in _flat(outer["rescue"])
        if "ansible.builtin.command" in t
    )
    playbook_dir = CREATE.parent
    path = argv.replace("{{ playbook_dir }}", str(playbook_dir))
    assert os.path.realpath(path) == str(REPO_ROOT / "scripts" / "incus-collect-diag.sh")
    assert os.access(path, os.X_OK)
