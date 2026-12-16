"""release-gate-matrix.yml can be re-run per group via workflow_dispatch.

Forgejo's API has no "rerun" endpoint. A dispatch on the tag ref with
``{"inputs": {"groups": "g2"}}`` starts only that group. Constraints (Forgejo
runner, see docs/ci-self-hosted.md): the ``matrix`` context is not available in a
job-level ``if`` and a dynamic matrix via a setup job does not work, so the
matrix stays static and every step is gated by ``if: env.GATE_RUN == 'true'``;
``GATE_RUN`` (job env, may use ``matrix``) is true on tag-push, for ``all`` or an
empty input, and for the group whose name equals the input.

Run: ``pytest tests/python/test_release_gate_dispatch.py``
"""

from __future__ import annotations

from pathlib import Path

import yaml

WF = Path(__file__).resolve().parents[2] / ".gitea" / "workflows" / "release-gate-matrix.yml"


def _wf() -> dict:
    return yaml.safe_load(WF.read_text())


def _on(wf: dict) -> dict:
    return wf["on"] if "on" in wf else wf[True]  # PyYAML reads the bare key `on` as True


def test_tag_push_trigger_is_unchanged():
    assert _on(_wf())["push"]["tags"] == ["v*"]


def test_workflow_dispatch_has_groups_choice_input():
    inp = _on(_wf())["workflow_dispatch"]["inputs"]["groups"]
    assert inp["type"] == "choice"
    assert inp["options"] == ["all", "g1", "g2"]
    assert inp["default"] == "all"


def test_matrix_stays_static_with_both_groups():
    inc = _wf()["jobs"]["molecule"]["strategy"]["matrix"]["include"]
    assert [m["name"] for m in inc] == ["g1", "g2"]


def test_gate_run_env_covers_push_all_and_named_group():
    expr = _wf()["jobs"]["molecule"]["env"]["GATE_RUN"]
    assert "matrix.name" in expr
    assert "github.event.inputs.groups" in expr
    assert "'all'" in expr
    assert "workflow_dispatch" in expr


def test_job_level_if_is_not_used():
    assert "if" not in _wf()["jobs"]["molecule"]


def test_every_step_is_gated():
    steps = _wf()["jobs"]["molecule"]["steps"]
    assert steps
    for s in steps:
        # the steps after `decide` also honour the skip decision of the final tag
        # (tests/python/test_release_gate_decide.py)
        assert s.get("if", "").startswith("env.GATE_RUN == 'true'"), s["name"]
