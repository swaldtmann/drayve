"""baseline-converge.yml must load the shared vars files of the *baseline* tree.

Since v0.13.0 ``drayve_hosts`` lives in ``ansible/vars/*.yml`` and is loaded with
``vars_files`` by every play. The upgrade scenario converges the baseline through
a nested ansible-playbook (``molecule/upgrade/baseline-converge.yml``) that has no
``vars_files``; the baseline roles then fail with "'drayve_hosts' is undefined"
(release gate run 202, v0.14.0-rc2). Baselines before v0.13.0 have no
``ansible/vars/`` and must keep working.

The test runs the vars-loading pre_tasks of the playbook for real against a fake
baseline tree, with and without ``ansible/vars/``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAYBOOK = REPO_ROOT / "molecule" / "upgrade" / "baseline-converge.yml"


def _vars_tasks() -> list:
    play = yaml.safe_load(PLAYBOOK.read_text())[0]
    tasks = play.get("pre_tasks") or []
    # the loader tasks: everything up to and including the include_vars task
    idx = [i for i, t in enumerate(tasks) if "ansible.builtin.include_vars" in t]
    assert idx, "baseline-converge.yml loads no vars files (no include_vars pre_task)"
    return tasks[: idx[-1] + 1]


def _run(tmp_path: Path, with_vars: bool) -> subprocess.CompletedProcess:
    baseline = tmp_path / "baseline"
    (baseline / "ansible").mkdir(parents=True)
    if with_vars:
        (baseline / "ansible" / "vars").mkdir()
        (baseline / "ansible" / "vars" / "drayve_hosts.yml").write_text(
            "drayve_hosts:\n  landing: \"landing.{{ drayve_domain }}\"\n"
        )
    probe = tmp_path / "probe.yml"
    probe.write_text(
        yaml.safe_dump(
            [{
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "vars": {"ops_repo_root": str(baseline), "drayve_domain": "probe.example.test"},
                "tasks": _vars_tasks()
                + [{"ansible.builtin.debug": {"msg": "RESULT {{ drayve_hosts.landing | default('UNSET') }}"}}],
            }]
        )
    )
    inv = tmp_path / "hosts"
    inv.write_text("localhost ansible_connection=local\n")
    return subprocess.run(
        ["ansible-playbook", "-i", str(inv), str(probe)],
        capture_output=True, text=True, cwd=tmp_path,
    )


def test_directory_check_runs_on_the_controller():
    """The play runs on the test VM (hosts: all), the baseline tree only exists on the controller.

    A plain ``stat`` would look on the VM, find nothing and skip the load (same
    error as run 202). The check must be a Jinja test (controller-side) or a stat
    delegated to localhost.
    """
    tasks = _vars_tasks()
    for t in tasks:
        if "ansible.builtin.stat" in t:
            assert t.get("delegate_to") == "localhost", "stat without delegate_to: localhost runs on the VM"
    load = tasks[-1]
    delegated_stat = any("ansible.builtin.stat" in t for t in tasks)
    assert delegated_stat or "is directory" in str(load.get("when")), "no controller-side directory check"


@pytest.fixture(autouse=True)
def _need_ansible():
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not on PATH")


def test_baseline_vars_loaded_when_present(tmp_path):
    proc = _run(tmp_path, with_vars=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "RESULT landing.probe.example.test" in proc.stdout


def test_old_baseline_without_vars_dir_does_not_break(tmp_path):
    proc = _run(tmp_path, with_vars=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "RESULT UNSET" in proc.stdout
