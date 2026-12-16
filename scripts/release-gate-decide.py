#!/usr/bin/env python3
"""Decide whether a final release tag may skip the full Molecule release gate.

The flow is: tag vX.Y.Z-rcN -> full matrix -> CHANGELOG commit -> tag vX.Y.Z. The
second matrix run adds nothing if the rc run was green and only documentation
changed since. The matrix is skipped ONLY if ALL of these hold:

* the tag is final (vX.Y.Z, no suffix);
* an rc tag of the same version exists; the highest one (numeric, rc10 > rc9) counts;
* that rc commit is an ancestor of the final commit;
* the diff rc..final contains documentation only: ``CHANGELOG.md`` and other ``*.md``
  in the repo root, and everything under ``docs/``;
* the gate run of exactly that rc commit succeeded for BOTH groups g1 and g2.

"Succeeded" comes from the commit statuses Forgejo Actions writes for every job
(forgejo services/actions/commit_status.go): context
``<workflow name> / <job name> (<event>)``, here ``<workflow> / molecule (<group
scenarios>, g1) (push)`` (matrix values are joined in key order: ``group``, ``name``).
They are read with ``GET /repos/{owner}/{repo}/commits/{sha}/status`` (latest state per
context) using the automatic job token. A skipped, cancelled, pending, missing or failed
status is not green. Any doubt (API unreachable, broken JSON, shallow checkout, unknown
path, any exception) means: run the full matrix.

Output: a human-readable decision (SKIP/RUN with the reason) on stdout and, if
``$GITHUB_OUTPUT`` is set, ``run=true|false`` there.

Usage (inside a checkout that has the tags and the history):
  CI_TOKEN=... scripts/release-gate-decide.py --tag v0.16.0 --repo owner/name \\
      --api-url https://git.example/api/v1 --workflow-name "Release Gate — Matrix (tag-push)"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from typing import NamedTuple
from pathlib import Path

GROUPS = ("g1", "g2")
JOB_PREFIX = "molecule ("  # job id `molecule` + matrix suffix, see the workflow
EVENT = "push"  # Forgejo names the event of a tag push "push"

_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+)(?:-rc(\d+))?$")


class Decision(NamedTuple):
    run: bool
    reason: str


def parse_tag(tag: str):
    """-> (version, rc number or None), or None if the tag is neither vX.Y.Z nor vX.Y.Z-rcN."""
    m = _TAG_RE.match(tag)
    if not m:
        return None
    return m.group(1), (int(m.group(2)) if m.group(2) is not None else None)


def highest_rc(version: str, tags) -> str | None:
    best, best_n = None, -1
    for t in tags:
        p = parse_tag(t)
        if p and p[0] == version and p[1] is not None and p[1] > best_n:
            best, best_n = t, p[1]
    return best


def docs_only(files) -> bool:
    """True if there is at least one file and every file is documentation."""
    if not files:
        return False
    for f in files:
        if not f or f.startswith("/") or ".." in f.split("/"):
            return False
        if f.startswith("docs/") and len(f) > len("docs/"):
            continue
        if "/" not in f and f.endswith(".md"):
            continue
        return False
    return True


def green_for_groups(statuses, workflow_name: str):
    """-> (True, "") if every group has >=1 matching status and all matching ones are success."""
    head = f"{workflow_name} / {JOB_PREFIX}"
    for g in GROUPS:
        tail = f", {g}) ({EVENT})"
        states = []
        for s in statuses:
            if not isinstance(s, dict):
                continue
            ctx = s.get("context")
            if isinstance(ctx, str) and ctx.startswith(head) and ctx.endswith(tail):
                states.append(s.get("status"))
        if not states:
            return False, f"no status for group {g}"
        if any(x != "success" for x in states):
            return False, f"group {g} is not green ({', '.join(map(str, states))})"
    return True, ""


def decide(tag, *, tags, is_shallow, commit_of, is_ancestor, changed_files, statuses,
           workflow_name) -> Decision:
    try:
        return _decide(tag, tags, is_shallow, commit_of, is_ancestor, changed_files,
                       statuses, workflow_name)
    except Exception as e:  # fail-safe: any doubt -> full matrix
        return Decision(True, f"error while deciding ({type(e).__name__}: {e}) -> full matrix")


def _decide(tag, tags, is_shallow, commit_of, is_ancestor, changed_files, statuses,
            workflow_name) -> Decision:
    parsed = parse_tag(tag)
    if parsed is None:
        return Decision(True, f"{tag!r} is not a release tag -> full matrix")
    version, rcn = parsed
    if rcn is not None:
        return Decision(True, f"{tag} is an rc tag -> full matrix (rc tags always run)")
    if is_shallow():
        return Decision(True, "shallow checkout, no history to compare -> full matrix")
    rc = highest_rc(version, tags())
    if rc is None:
        return Decision(True, f"no rc tag for {version} -> full matrix")
    rc_sha, final_sha = commit_of(rc), commit_of(tag)
    if not is_ancestor(rc_sha, final_sha):
        return Decision(True, f"{rc} ({rc_sha}) is not an ancestor of {tag} ({final_sha}) -> full matrix")
    files = changed_files(rc_sha, final_sha)
    if rc_sha != final_sha and not docs_only(files):
        shown = ", ".join(files[:10]) + (" ..." if len(files) > 10 else "") if files else "(none)"
        return Decision(True, f"{rc}..{tag} is not documentation-only: {shown} -> full matrix")
    ok, why = green_for_groups(statuses(rc_sha), workflow_name)
    if not ok:
        return Decision(True, f"gate run of {rc} ({rc_sha}): {why} -> full matrix")
    shown = ", ".join(files[:10]) if files else "(no changes)"
    return Decision(False, f"{rc} ({rc_sha}) was green for g1 and g2; {rc}..{tag} changed "
                           f"documentation only: {shown}")


class Git:
    def __init__(self, cwd):
        self.cwd = str(cwd)

    def _run(self, *args, check=True):
        return subprocess.run(["git", *args], cwd=self.cwd, check=check,
                              capture_output=True, text=True)

    def tags(self):
        return self._run("tag", "-l", "v*").stdout.split()

    def is_shallow(self):
        return self._run("rev-parse", "--is-shallow-repository").stdout.strip() != "false"

    def commit_of(self, ref):
        return self._run("rev-parse", "--verify", f"refs/tags/{ref}^{{commit}}").stdout.strip()

    def is_ancestor(self, a, b):
        return self._run("merge-base", "--is-ancestor", a, b, check=False).returncode == 0

    def changed_files(self, a, b):
        # --no-renames: a rename lists old and new path, so moving a file out of docs/ counts.
        return self._run("diff", "--name-only", "--no-renames", a, b).stdout.splitlines()


def fetch_statuses(api_url, repo, sha, token, timeout=20):
    url = f"{api_url.rstrip('/')}/repos/{repo}/commits/{sha}/status?limit=100"
    req = urllib.request.Request(url, headers={"Authorization": f"token {token}",
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (trusted server URL)
        data = json.load(r)
    if not isinstance(data, dict) or not isinstance(data.get("statuses"), list):
        raise ValueError("unexpected status payload")
    return data["statuses"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tag", required=True)
    ap.add_argument("--repo", required=True, help="owner/name")
    ap.add_argument("--api-url", required=True, help="e.g. https://git.example/api/v1")
    ap.add_argument("--workflow-name", required=True)
    ap.add_argument("--git-dir", default=".")
    a = ap.parse_args(argv)

    git = Git(a.git_dir)
    token = os.environ.get("CI_TOKEN", "")

    def statuses(sha):
        if not token:
            raise RuntimeError("no CI_TOKEN")
        return fetch_statuses(a.api_url, a.repo, sha, token)

    d = decide(a.tag, tags=git.tags, is_shallow=git.is_shallow, commit_of=git.commit_of,
               is_ancestor=git.is_ancestor, changed_files=git.changed_files,
               statuses=statuses, workflow_name=a.workflow_name)
    print(f"release gate decision for {a.tag}: {'RUN full matrix' if d.run else 'SKIP matrix'}")
    print(f"reason: {d.reason}")
    line = f"run={'true' if d.run else 'false'}"
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(line + "\n")
    else:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
