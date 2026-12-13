"""Molecule create.yml: no apt at boot on a prebaked image, diagnostics on failure.

Rendered here without Ansible: the ``user_data`` template of the task
"Build cloud-init user-data" goes through Jinja with Ansible's block settings
(trim_blocks), the ``image_prebaked`` expression through a native-types
environment with ``lookup`` replaced by an env reader.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
CREATE = REPO_ROOT / ".config" / "molecule" / "default" / "create.yml"
WORKFLOWS = REPO_ROOT / ".gitea" / "workflows"
ENV_VAR = "DRAYVE_MOLECULE_IMAGE_PREBAKED"
KEY = "ssh-ed25519 AAAATESTKEY test"


def _play() -> dict:
    return yaml.safe_load(CREATE.read_text())[0]


def _flat(tasks):
    for t in tasks:
        yield t
        for k in ("block", "rescue", "always"):
            yield from _flat(t.get(k, []))


def _task(name: str) -> dict:
    return next(t for t in _flat(_play()["tasks"]) if t.get("name") == name)


def _render_user_data(prebaked: bool) -> dict:
    tpl = _task("Build cloud-init user-data (root login with the per-run key)")
    text = tpl["ansible.builtin.set_fact"]["user_data"]
    out = Environment(trim_blocks=True).from_string(text).render(
        image_prebaked=prebaked, generated_ssh_key={"public_key": KEY}
    )
    assert out.startswith("#cloud-config")
    return yaml.safe_load(out)


def _prebaked_from_env(value):
    expr = _play()["vars"]["image_prebaked"]
    env = NativeEnvironment()
    # Ansible's bool filter: 1/yes/true/on (case-insensitive) are true
    env.filters["bool"] = lambda v: str(v).strip().lower() in ("1", "yes", "true", "on")
    env.globals["lookup"] = lambda _kind, name: value if name == ENV_VAR else ""
    # tests/ may run with the variable set in the outer shell; the reader above wins
    return env.from_string(expr).render()


def test_prebaked_image_has_no_package_update():
    ud = _render_user_data(True)
    assert "package_update" not in ud
    assert "packages" not in ud


def test_stock_image_still_installs_sshd():
    ud = _render_user_data(False)
    assert ud["package_update"] is True
    assert ud["packages"] == ["openssh-server"]


@pytest.mark.parametrize("prebaked", [True, False])
def test_ssh_key_and_root_unlock_stay(prebaked):
    ud = _render_user_data(prebaked)
    assert ud["users"][0]["ssh_authorized_keys"] == [KEY]
    assert ud["disable_root"] is False
    assert ud["runcmd"] == [["usermod", "-p", "*", "root"]]


@pytest.mark.parametrize(
    "value, expected",
    [("", False), ("0", False), ("false", False), ("1", True), ("true", True)],
)
def test_prebaked_flag_defaults_to_stock(value, expected):
    assert bool(_prebaked_from_env(value)) is expected


def test_wait_for_cloud_init_dumps_logs_before_failing():
    wait = _task("Wait for cloud-init to finish")
    assert "block" in wait
    rescue = wait["rescue"]
    text = yaml.dump(rescue)
    assert "cloud-init" in text and "status" in text and "--long" in text
    assert "/var/log/cloud-init.log" in text
    assert "/var/log/cloud-init-output.log" in text
    # output must survive molecule's no_log, and the last step still fails
    assert any(t.get("no_log") is False for t in rescue)
    assert "ansible.builtin.fail" in rescue[-1]
    # no Ansible-level retry (until/retries do not combine with async polling);
    # the agent-drop retry lives in the wrapper script, see below
    assert "retries" not in yaml.dump(wait["block"])


def _run_wait_script(tmp_path, rcs):
    """Run the real wrapper argv with a fake ``incus`` returning ``rcs`` in order."""
    argv = _task("Wait for cloud-init status")["ansible.builtin.command"]["argv"]
    assert argv[:2] == ["sh", "-c"], argv
    argv = [a.replace("{{ item.incus_name }}", "vm1") for a in argv]
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    (bindir / "incus").write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {calls}\n'
        f'n=$(wc -l < {calls})\n'
        f'set -- {" ".join(str(r) for r in rcs)}\n'
        'if [ "$n" -le "$#" ]; then shift $((n - 1)); exit "$1"; fi\n'
        'exit 0\n'
    )
    (bindir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    for f in bindir.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    r = subprocess.run(argv, env=env, capture_output=True, text=True)
    return r, len(calls.read_text().splitlines())


@pytest.mark.parametrize("rc", [0, 2])
def test_wait_ok_codes_pass_through_without_retry(tmp_path, rc):
    r, n = _run_wait_script(tmp_path, [rc])
    assert (r.returncode, n) == (rc, 1)
    assert "retry" not in r.stdout


def test_wait_rc1_status_error_is_not_retried(tmp_path):
    r, n = _run_wait_script(tmp_path, [1, 0])
    assert (r.returncode, n) == (1, 1)
    assert "retry" not in r.stdout


def test_wait_rc255_retries_then_succeeds(tmp_path):
    r, n = _run_wait_script(tmp_path, [255, 255, 0])
    assert (r.returncode, n) == (0, 3)
    assert "agent connection lost (rc 255), retry 1/3" in r.stdout
    assert "agent connection lost (rc 255), retry 2/3" in r.stdout


def test_wait_rc255_gives_up_after_three_retries(tmp_path):
    r, n = _run_wait_script(tmp_path, [255] * 10)
    assert (r.returncode, n) == (255, 4)
    assert "retry 3/3" in r.stdout and "retry 4/3" not in r.stdout


def test_wait_rc255_then_real_error_keeps_error_rc(tmp_path):
    r, n = _run_wait_script(tmp_path, [255, 1])
    assert (r.returncode, n) == (1, 2)


@pytest.mark.parametrize("name", ["release-gate-matrix.yml", "release-gate-single.yml"])
def test_workflows_flag_prebaked_image_only_for_base(name):
    text = (WORKFLOWS / name).read_text()
    wf = yaml.safe_load(text)
    envs = [j.get("env", {}) for j in wf["jobs"].values() if "molecule" in str(j)]
    assert any(e.get(ENV_VAR) == "1" and e.get("DRAYVE_MOLECULE_INCUS_IMAGE") == "u24c-base" for e in envs)
    # the stock image (scenario basic) must not carry the flag
    runs = "\n".join(st.get("run", "") for j in wf["jobs"].values() for st in j.get("steps", []))
    basic = [ln for ln in runs.splitlines() if "= basic" in ln]
    assert basic and all("prebaked" in ln.lower() for ln in basic)
