"""Admins (superuser or members of the admin group) must set up a second factor.

Everyone else keeps the upstream behaviour (password alone; a user who already
has a device is asked by the default MFA stage as before). The default flow and
its stages are blueprint-managed and overwritten on authentik updates, so the
bootstrap adds its *own* objects (name prefix ``drayve-``) and only binds them:

  own TOTP setup stage + own authenticator-validate stage (not_configured_action
  ``configure``) bound to ``default-authentication-flow`` after the default MFA
  stage, gated by an expression policy "admin and has no device yet".

Rendered template loaded as a module, HTTP faked; no network.
"""

from __future__ import annotations

import sys
import types
import urllib.error

import pytest

from test_authentik_bootstrap_flows import bootstrap  # noqa: F401  (fixture)

FLOW_SLUG = "default-authentication-flow"
DEFAULT_MFA_STAGE = "default-authentication-mfa-validation"


class RecordingAPI:
    """In-memory authentik: list-by-name, POST creates, PATCH updates."""

    def __init__(self):
        self.objects = {}  # path-prefix -> list of dicts
        self.log = []
        self._n = 0

    def _split(self, path):
        base, _, query = path.partition("?")
        return base, dict(p.split("=", 1) for p in query.split("&") if "=" in p)

    def get(self, path):
        base, q = self._split(path)
        if base == "/flows/instances/":
            assert q["slug"] == FLOW_SLUG
            return {"results": [{"pk": "flow-pk", "slug": FLOW_SLUG}]}
        rows = self.objects.get(base, [])
        if base == "/policies/bindings/" and "target" in q:
            # Real authentik 2026.8: ``target`` is a choice filter on the PolicyBindingModel
            # uuid (``policybindingmodel_ptr_id`` of the flow binding); the binding's own pk
            # is rejected with HTTP 400 "Select a valid choice".
            if q["target"] not in {r["policybindingmodel_ptr_id"] for r in self.objects.get("/flows/bindings/", [])}:
                raise urllib.error.HTTPError(path, 400, "Bad Request", {}, None)
            owner = next(r for r in self.objects["/flows/bindings/"]
                         if r["policybindingmodel_ptr_id"] == q["target"])
            rows = [r for r in rows if r["target"] == owner["pk"]]
            q = {k: v for k, v in q.items() if k != "target"}
        for k, v in q.items():
            if k != "page_size":
                rows = [r for r in rows if str(r.get(k)) == v]
        return {"results": rows}

    def post(self, path, data):
        self.log.append(("POST", path, data))
        self._n += 1
        row = dict(data, pk=f"pk-{self._n}")
        if path == "/flows/bindings/":
            row["policybindingmodel_ptr_id"] = f"pbm-{self._n}"
        self.objects.setdefault(path, []).append(row)
        return row

    def patch(self, path, data):
        self.log.append(("PATCH", path, data))
        base, pk = path.rstrip("/").rsplit("/", 1)
        for r in self.objects.get(base + "/", []):
            if r["pk"] == pk:
                r.update(data)
        return {}

    def rows(self, path):
        return self.objects.get(path, [])


def run(bootstrap, api, group="infra-admins"):
    bootstrap.ensure_admin_mfa(api, group)
    return api


def test_totp_setup_stage_created(bootstrap):
    api = run(bootstrap, RecordingAPI())
    assert len(api.rows("/stages/authenticator/totp/")) == 1


def test_validate_stage_forces_configure_with_totp_setup(bootstrap):
    api = run(bootstrap, RecordingAPI())
    totp = api.rows("/stages/authenticator/totp/")[0]
    (val,) = api.rows("/stages/authenticator/validate/")
    assert val["not_configured_action"] == "configure"
    assert "totp" in val["device_classes"]
    assert val["configuration_stages"] == [totp["pk"]]


def test_own_stage_bound_to_default_auth_flow_after_default_mfa(bootstrap):
    api = run(bootstrap, RecordingAPI())
    (val,) = api.rows("/stages/authenticator/validate/")
    (bind,) = api.rows("/flows/bindings/")
    assert bind["target"] == "flow-pk"
    assert bind["stage"] == val["pk"]
    assert 30 < bind["order"] < 100  # after default MFA (30), before login (100)
    assert bind["policy_engine_mode"] == "any"


def test_binding_is_gated_by_admin_policy_not_flow_wide(bootstrap):
    api = run(bootstrap, RecordingAPI())
    (bind,) = api.rows("/flows/bindings/")
    (pol,) = api.rows("/policies/expression/")
    (pb,) = api.rows("/policies/bindings/")
    assert pb["target"] == bind["pk"]
    assert pb["policy"] == pol["pk"]
    assert pb["negate"] is False


def test_default_stages_are_never_touched(bootstrap):
    api = run(bootstrap, RecordingAPI())
    for _, path, data in api.log:
        assert DEFAULT_MFA_STAGE not in path
        assert "default-" not in str(data.get("name", ""))


def _policy_fn(expression, superusers, group_members, devices):
    """Evaluate the policy expression body like authentik does (stubbed helpers)."""
    mod = types.ModuleType("authentik.stages.authenticator")
    mod.user_has_device = lambda user, *a, **k: user in devices
    sys.modules.setdefault("authentik", types.ModuleType("authentik"))
    sys.modules.setdefault("authentik.stages", types.ModuleType("authentik.stages"))
    sys.modules["authentik.stages.authenticator"] = mod
    body = "def _f(request, ak_is_group_member):\n" + "".join(
        "    " + line + "\n" for line in expression.splitlines()
    )
    ns = {}
    exec(body, ns)  # noqa: S102 - test-only, own template output

    class U:
        def __init__(self, name):
            self.name, self.is_superuser = name, name in superusers

        def __hash__(self):
            return hash(self.name)

        def __eq__(self, o):
            return self.name == o.name

    def check(name):
        u = U(name)
        req = types.SimpleNamespace(user=u)
        return ns["_f"](req, lambda user, name=None: user.name in group_members)

    return check


@pytest.mark.parametrize(
    "user,expected",
    [
        ("root", True),       # superuser without device
        ("anna", True),       # group member without device
        ("sw", False),        # plain user without device: unchanged
        ("anna-dev", False),  # admin WITH device: default stage asks, no 2nd prompt
        ("sw-dev", False),
    ],
)
def test_policy_expression_semantics(bootstrap, user, expected):
    api = run(bootstrap, RecordingAPI(), group="infra-admins")
    expr = api.rows("/policies/expression/")[0]["expression"]
    # has_device needs identity by name; patch via set of U-equal names
    check = _policy_fn(expr, {"root"}, {"anna", "anna-dev"}, _Devices({"anna-dev", "sw-dev"}))
    assert bool(check(user)) is expected


class _Devices:
    def __init__(self, names):
        self.names = names

    def __contains__(self, user):
        return user.name in self.names


def test_group_name_is_embedded_safely(bootstrap):
    api = run(bootstrap, RecordingAPI(), group='odd"name\'x')
    expr = api.rows("/policies/expression/")[0]["expression"]
    compile("def f():\n" + "".join("  " + line + "\n" for line in expr.splitlines()), "p", "exec")


def test_rerun_is_idempotent(bootstrap):
    api = RecordingAPI()
    run(bootstrap, api)
    n = {p: len(r) for p, r in api.objects.items()}
    run(bootstrap, api)
    assert {p: len(r) for p, r in api.objects.items()} == n


def test_main_calls_ensure_admin_mfa(bootstrap):
    src = open(bootstrap.__file__).read()
    main = src[src.index("def main():"):]
    assert "ensure_admin_mfa(api, ADMIN_GROUP)" in main
