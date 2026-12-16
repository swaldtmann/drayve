"""scripts/release-gate-decide.py decides whether a final release tag may skip the matrix.

The final tag vX.Y.Z skips the full Molecule matrix only if ALL hold: it is a final
tag; an rc tag of the same version exists; the highest rc (numeric: rc10 > rc9) is an
ancestor of the final commit; the diff rc..final touches documentation only; the gate
run of exactly that rc commit succeeded for BOTH groups g1 and g2 (commit statuses
written by Forgejo Actions: context "<workflow> / <job> (push)"). Every doubt -> run.

Run: ``uv run --with pyyaml --with pytest --with pytest-cov python -m pytest
tests/python/test_release_gate_decide.py --cov=scripts --cov-report=term-missing``
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "release-gate-decide.py"
WF = ROOT / ".gitea" / "workflows" / "release-gate-matrix.yml"


def _load():
    spec = importlib.util.spec_from_file_location("release_gate_decide", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rgd = _load()

WFNAME = "Release Gate — Matrix (tag-push)"
G1 = f"{WFNAME} / molecule (basic auth-none authentik authentik-ldap, g1) (push)"
G2 = f"{WFNAME} / molecule (light sops backup backup-kedge integration upgrade, g2) (push)"


def st(ctx, state="success"):
    return {"context": ctx, "status": state}


GREEN = [st(G1), st(G2)]


# --- parse_tag / highest_rc ------------------------------------------------------

@pytest.mark.parametrize("tag,expected", [
    ("v0.16.0", ("0.16.0", None)),
    ("v0.16.0-rc1", ("0.16.0", 1)),
    ("v1.2.3-rc10", ("1.2.3", 10)),
    ("v0.16.0-beta1", None),
    ("v0.16", None),
    ("0.16.0", None),
    ("v0.16.0-rc", None),
    ("", None),
])
def test_parse_tag(tag, expected):
    assert rgd.parse_tag(tag) == expected


def test_highest_rc_is_numeric_not_lexical():
    tags = ["v0.16.0-rc9", "v0.16.0-rc10", "v0.16.0-rc2", "v0.15.0-rc99", "v0.16.0", "junk"]
    assert rgd.highest_rc("0.16.0", tags) == "v0.16.0-rc10"


def test_highest_rc_none_without_rc():
    assert rgd.highest_rc("0.16.0", ["v0.16.0", "v0.15.0-rc1"]) is None


# --- docs-only classification -----------------------------------------------------

@pytest.mark.parametrize("files", [
    ["CHANGELOG.md"],
    ["CHANGELOG.md", "README.md", "docs/testing.md", "docs/img/a.png"],
    ["SECURITY.md"],
])
def test_docs_only_true(files):
    assert rgd.docs_only(files) is True


@pytest.mark.parametrize("files", [
    [],                                   # empty diff is not "docs only": undeterminable
    ["CHANGELOG.md", "ansible/roles/x/tasks/main.yml"],
    ["scripts/foo.sh"],
    ["notes.txt"],                        # root file that is not *.md
    ["sub/README.md"],                    # *.md outside root and docs/
    ["docsx/a.md"],
    ["docs"],                             # a file named docs
    [".gitea/workflows/release-gate-matrix.yml"],
    ["../CHANGELOG.md"],
    [""],
])
def test_docs_only_false(files):
    assert rgd.docs_only(files) is False


# --- green_for_groups --------------------------------------------------------------

def test_green_both_groups():
    assert rgd.green_for_groups(GREEN, WFNAME) == (True, "")


@pytest.mark.parametrize("statuses,needle", [
    ([], "g1"),
    ([st(G1)], "g2"),
    ([st(G2)], "g1"),
    ([st(G1), st(G2, "failure")], "g2"),
    ([st(G1), st(G2, "pending")], "g2"),
    ([st(G1, "error"), st(G2)], "g1"),
    ([st(G1, "skipped"), st(G2)], "g1"),
    ([st(G1, "warning"), st(G2)], "g1"),
    ([st(G1), st("Other / x (push)")], "g2"),
    # same group name but another event (dispatch/PR) or another workflow does not count
    ([st(G1), st(G2.replace("(push)", "(pull_request)"))], "g2"),
    ([st(G1), st(G2.replace("Release Gate", "Other Gate"))], "g2"),
    ([st(G1), st(G2.replace("molecule (", "other ("))], "g2"),
    # prefix of a longer name must not match: "g12"
    ([st(G1), st(G2.replace(", g2)", ", g12)"))], "g2"),
])
def test_not_green(statuses, needle):
    ok, why = rgd.green_for_groups(statuses, WFNAME)
    assert ok is False
    assert needle in why


def test_duplicate_context_all_must_be_green():
    ok, _ = rgd.green_for_groups([st(G1), st(G1, "failure"), st(G2)], WFNAME)
    assert ok is False


def test_malformed_status_entries_are_not_green():
    ok, _ = rgd.green_for_groups([{"nope": 1}, "str", None, st(G2)], WFNAME)
    assert ok is False


# --- decide() (pure logic, git/API injected) ----------------------------------------

class Env:
    """Fake of the git/API side; every field can be broken per test."""

    def __init__(self, **kw):
        self.tags = kw.get("tags", ["v0.16.0-rc1", "v0.16.0"])
        self.shallow = kw.get("shallow", False)
        self.rc_sha = kw.get("rc_sha", "a" * 40)
        self.final_sha = kw.get("final_sha", "b" * 40)
        self.ancestor = kw.get("ancestor", True)
        self.files = kw.get("files", ["CHANGELOG.md"])
        self.statuses = kw.get("statuses", GREEN)
        self.exc = kw.get("exc")

    def call(self, tag="v0.16.0"):
        return rgd.decide(
            tag,
            tags=lambda: self.tags,
            is_shallow=lambda: self.shallow,
            commit_of=lambda t: self.rc_sha if t != tag else self.final_sha,
            is_ancestor=lambda a, b: self.ancestor,
            changed_files=lambda a, b: self.files,
            statuses=self._statuses,
            workflow_name=WFNAME,
        )

    def _statuses(self, sha):
        if self.exc:
            raise self.exc
        assert sha == self.rc_sha  # the status of exactly the rc commit is asked
        return self.statuses


def test_skip_final_after_green_rc_with_changelog_only():
    d = Env().call()
    assert d.run is False
    assert "v0.16.0-rc1" in d.reason and "CHANGELOG.md" in d.reason
    assert "a" * 40 in d.reason


def test_code_change_after_rc_runs_full():
    d = Env(files=["CHANGELOG.md", "ansible/roles/common/tasks/main.yml"]).call()
    assert d.run is True and "ansible/roles/common/tasks/main.yml" in d.reason


def test_empty_diff_means_rc_is_final_commit_and_skips():
    d = Env(files=[], final_sha="a" * 40).call()
    assert d.run is False


def test_empty_diff_with_different_commits_runs():
    assert Env(files=[]).call().run is True


@pytest.mark.parametrize("statuses", [
    [st(G1, "failure"), st(G2)],
    [st(G1), st(G2, "failure")],
    [st(G1)],
    [st(G1), st(G2, "pending")],
    [],
])
def test_rc_not_fully_green_runs_full(statuses):
    assert Env(statuses=statuses).call().run is True


def test_no_rc_runs_full():
    d = Env(tags=["v0.16.0", "v0.15.0-rc1"]).call()
    assert d.run is True and "no rc tag" in d.reason


def test_rc_not_ancestor_runs_full():
    d = Env(ancestor=False).call()
    assert d.run is True and "ancestor" in d.reason


def test_rc10_is_picked_over_rc9():
    seen = []
    env = Env(tags=["v0.16.0-rc9", "v0.16.0-rc10", "v0.16.0"])
    d = rgd.decide(
        "v0.16.0",
        tags=lambda: env.tags,
        is_shallow=lambda: False,
        commit_of=lambda t: seen.append(t) or ("a" * 40 if t != "v0.16.0" else "b" * 40),
        is_ancestor=lambda a, b: True,
        changed_files=lambda a, b: ["CHANGELOG.md"],
        statuses=lambda sha: GREEN,
        workflow_name=WFNAME,
    )
    assert d.run is False and "v0.16.0-rc10" in d.reason
    assert "v0.16.0-rc9" not in seen


def test_rc_tag_itself_runs_full():
    d = Env(tags=["v0.16.0-rc1"]).call("v0.16.0-rc1")
    assert d.run is True and "rc" in d.reason


@pytest.mark.parametrize("tag", ["v0.16.0-beta1", "main", ""])
def test_unknown_tag_runs_full(tag):
    assert Env().call(tag).run is True


def test_shallow_checkout_runs_full():
    d = Env(shallow=True).call()
    assert d.run is True and "shallow" in d.reason


@pytest.mark.parametrize("exc", [RuntimeError("api down"), OSError("net"), ValueError("bad json")])
def test_any_error_runs_full(exc):
    d = Env(exc=exc).call()
    assert d.run is True and "error" in d.reason


def test_git_error_runs_full():
    def boom(*a):
        raise subprocess.CalledProcessError(128, "git")
    d = rgd.decide("v0.16.0", tags=lambda: ["v0.16.0-rc1"], is_shallow=lambda: False,
                   commit_of=boom, is_ancestor=lambda a, b: True,
                   changed_files=lambda a, b: [], statuses=lambda s: GREEN,
                   workflow_name=WFNAME)
    assert d.run is True and "error" in d.reason


# --- fetch_statuses against a local HTTP server --------------------------------------

class _H(BaseHTTPRequestHandler):
    mode = "ok"
    seen: list = []

    def do_GET(self):  # noqa: N802
        _H.seen.append((self.path, self.headers.get("Authorization")))
        if _H.mode == "ok":
            body, code = json.dumps({"state": "success", "statuses": GREEN}), 200
        elif _H.mode == "badjson":
            body, code = "<html>", 200
        elif _H.mode == "notdict":
            body, code = "[]", 200
        elif _H.mode == "nostatuses":
            body, code = json.dumps({"state": "pending"}), 200
        else:
            body, code = "{}", 403
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), _H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    _H.seen = []
    yield f"http://127.0.0.1:{srv.server_port}/api/v1"
    srv.shutdown()


def test_fetch_statuses_uses_combined_status_endpoint_and_token(server):
    _H.mode = "ok"
    out = rgd.fetch_statuses(server, "stephan/drayve", "a" * 40, "TOK")
    assert out == GREEN
    path, auth = _H.seen[0]
    assert path.startswith(f"/api/v1/repos/stephan/drayve/commits/{'a' * 40}/status")
    assert "limit=" in path
    assert auth == "token TOK"


@pytest.mark.parametrize("mode", ["badjson", "notdict", "nostatuses", "forbidden"])
def test_fetch_statuses_errors_raise(server, mode):
    _H.mode = mode
    with pytest.raises(Exception):
        rgd.fetch_statuses(server, "stephan/drayve", "a" * 40, "TOK")


def test_fetch_statuses_unreachable_raises():
    with pytest.raises(Exception):
        rgd.fetch_statuses("http://127.0.0.1:9/api/v1", "o/r", "a" * 40, "T", timeout=1)


# --- real git repo ---------------------------------------------------------------------

def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                               "HOME": str(cwd), "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"}
                          ).stdout


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    (r / "CHANGELOG.md").write_text("a\n")
    (r / "code.sh").write_text("a\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "one")
    _git(r, "tag", "-a", "v1.0.0-rc1", "-m", "rc1")  # annotated: must be peeled to the commit
    (r / "CHANGELOG.md").write_text("b\n")
    (r / "docs").mkdir()
    (r / "docs" / "x.md").write_text("d\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "two")
    _git(r, "tag", "v1.0.0")
    return r


def test_git_helpers(repo):
    g = rgd.Git(repo)
    assert sorted(g.tags()) == ["v1.0.0", "v1.0.0-rc1"]
    assert g.is_shallow() is False
    rc, fin = g.commit_of("v1.0.0-rc1"), g.commit_of("v1.0.0")
    assert rc == _git(repo, "rev-parse", "v1.0.0-rc1^{commit}").strip() and rc != fin
    assert g.is_ancestor(rc, fin) is True
    assert g.is_ancestor(fin, rc) is False
    assert sorted(g.changed_files(rc, fin)) == ["CHANGELOG.md", "docs/x.md"]


def test_git_diff_reports_renames_with_both_paths(repo):
    rc = rgd.Git(repo).commit_of("v1.0.0-rc1")
    _git(repo, "mv", "code.sh", "docs/code.md")
    _git(repo, "commit", "-q", "-m", "mv")
    files = rgd.Git(repo).changed_files(rc, "HEAD")
    assert "code.sh" in files and "docs/code.md" in files


def test_git_shallow_clone_detected(repo, tmp_path):
    clone = tmp_path / "c"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(clone)], check=True)
    assert rgd.Git(clone).is_shallow() is True


# --- main(): output, exit code, GITHUB_OUTPUT ---------------------------------------------

def _mk_main_env(monkeypatch, tmp_path, **extra):
    out = tmp_path / "gh_out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("CI_TOKEN", "TOK")
    for k, v in extra.items():
        monkeypatch.setenv(k, v)
    return out


def test_main_skip_writes_output_and_log(repo, server, monkeypatch, tmp_path, capsys):
    out = _mk_main_env(monkeypatch, tmp_path)
    _H.mode = "ok"
    # the fake API returns GREEN regardless of sha; workflow name matches
    rc = rgd.main(["--tag", "v1.0.0", "--repo", "stephan/drayve", "--api-url", server,
                   "--workflow-name", WFNAME, "--git-dir", str(repo)])
    assert rc == 0
    assert out.read_text().strip() == "run=false"
    log = capsys.readouterr().out
    assert "SKIP" in log and "v1.0.0-rc1" in log and "CHANGELOG.md" in log


def test_main_runs_when_code_changed(repo, server, monkeypatch, tmp_path, capsys):
    out = _mk_main_env(monkeypatch, tmp_path)
    (repo / "code.sh").write_text("changed\n")
    _git(repo, "commit", "-q", "-am", "code")
    _git(repo, "tag", "-f", "v1.0.0")
    _H.mode = "ok"
    rc = rgd.main(["--tag", "v1.0.0", "--repo", "stephan/drayve", "--api-url", server,
                   "--workflow-name", WFNAME, "--git-dir", str(repo)])
    assert rc == 0 and out.read_text().strip() == "run=true"
    log = capsys.readouterr().out
    assert "RUN" in log and "code.sh" in log


def test_main_runs_on_api_error(repo, server, monkeypatch, tmp_path):
    out = _mk_main_env(monkeypatch, tmp_path)
    _H.mode = "forbidden"
    rgd.main(["--tag", "v1.0.0", "--repo", "stephan/drayve", "--api-url", server,
              "--workflow-name", WFNAME, "--git-dir", str(repo)])
    assert out.read_text().strip() == "run=true"


def test_main_runs_when_not_a_git_dir(server, monkeypatch, tmp_path):
    out = _mk_main_env(monkeypatch, tmp_path)
    rgd.main(["--tag", "v1.0.0", "--repo", "o/r", "--api-url", server,
              "--workflow-name", WFNAME, "--git-dir", str(tmp_path / "nope")])
    assert out.read_text().strip() == "run=true"


def test_main_without_github_output_still_prints(repo, server, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setenv("CI_TOKEN", "TOK")
    _H.mode = "ok"
    assert rgd.main(["--tag", "v1.0.0", "--repo", "o/r", "--api-url", server,
                     "--workflow-name", WFNAME, "--git-dir", str(repo)]) == 0
    assert "run=false" in capsys.readouterr().out


def test_main_runs_without_token(repo, server, monkeypatch, tmp_path):
    out = _mk_main_env(monkeypatch, tmp_path)
    monkeypatch.delenv("CI_TOKEN")
    rgd.main(["--tag", "v1.0.0", "--repo", "o/r", "--api-url", server,
              "--workflow-name", WFNAME, "--git-dir", str(repo)])
    assert out.read_text().strip() == "run=true"


# --- workflow wiring --------------------------------------------------------------------------

def _steps():
    return yaml.safe_load(WF.read_text())["jobs"]["molecule"]["steps"]


def test_workflow_has_decide_step_with_id_before_installs():
    steps = _steps()
    names = [s.get("name", "") for s in steps]
    idx = next(i for i, s in enumerate(steps) if s.get("id") == "decide")
    assert idx > names.index("Checkout")
    assert idx < names.index("Install dependencies")
    assert "release-gate-decide.py" in steps[idx]["run"]
    assert "github.event_name != 'workflow_dispatch'" in steps[idx]["if"]


def test_workflow_decide_step_never_fails_the_job():
    run = next(s for s in _steps() if s.get("id") == "decide")["run"]
    assert "run=true" in run  # fallback when the script itself breaks


def test_workflow_skippable_steps_honour_decision():
    steps = _steps()
    di = next(i for i, s in enumerate(steps) if s.get("id") == "decide")
    for s in steps[di + 1:]:
        assert "steps.decide.outputs.run != 'false'" in s["if"], s["name"]
        assert "env.GATE_RUN == 'true'" in s["if"], s["name"]


def test_workflow_passes_token_via_env_not_inline():
    s = next(s for s in _steps() if s.get("id") == "decide")
    assert s["env"]["CI_TOKEN"] == "${{ github.token }}"
    assert "${{ github.token }}" not in s["run"]
