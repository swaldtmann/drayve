"""Tests for ``auth.provider: authentik_remote``.

A site without an Authentik of its own protects its services with Traefik
forwardAuth against a central Authentik on another host. The Authentik proxy
provider runs in domain-level forward-auth mode (cookie valid for a shared
parent domain, login and callback served by the central Authentik host), so
the site needs no ``/outpost.goauthentik.io/`` routes of its own.
Doc: https://docs.goauthentik.io/add-secure-apps/providers/proxy/create-proxy-provider/
("Forward auth (domain level)").

Covers:
  - Schema: provider enum, ``auth.remote.cookie_domain``.
  - Traefik role: forwardAuth middleware, stale-file cleanup, no Authentik
    container or outpost router in compose.
  - Landing page link.
  - Fail-early checks (scripts/validate-stack.py and the Ansible preflight
    ``ansible/tasks/auth_preflight.yml``): required keys, https, exact
    forward-auth path, cookie domain syntax, site hosts below the cookie domain.

Run: ``pytest tests/python/test_authentik_remote.py``
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml
from hosts_ctx import default_hosts

REPO_ROOT = Path(__file__).resolve().parents[2]
TRAEFIK_TASKS = REPO_ROOT / "ansible" / "roles" / "traefik" / "tasks" / "main.yml"
COMPOSE_DIR = REPO_ROOT / "ansible" / "templates"
PREFLIGHT_TASKS = REPO_ROOT / "ansible" / "tasks" / "auth_preflight.yml"
VALIDATOR_PATH = REPO_ROOT / "scripts" / "validate-stack.py"
SCHEMA_PATH = REPO_ROOT / "config" / "stack.schema.yaml"

DOMAIN = "mon.stream.example.org"
FWD_URL = "https://auth.stream.example.org/outpost.goauthentik.io/auth/traefik"
REMOTE = {"forward_auth_url": FWD_URL, "cookie_domain": "stream.example.org"}
AUTH = {"provider": "authentik_remote", "remote": REMOTE}
HEADERS = ["X-authentik-username", "X-authentik-groups", "X-authentik-email", "X-authentik-uid"]


# ---- helpers ---------------------------------------------------------------


def _auth_middleware_tasks(auth_provider: str, ansible_jinja_env, **ctx: object) -> list[dict]:
    env = ansible_jinja_env(REPO_ROOT)
    tasks = yaml.safe_load(TRAEFIK_TASKS.read_text())
    context = {"auth_provider": auth_provider, **ctx}
    rendered = []
    for task in tasks:
        copy = task.get("ansible.builtin.copy")
        if not copy or not Path(copy.get("dest", "")).name.startswith("auth-"):
            continue
        if not env.compile_expression(task["when"])(**context):
            continue
        rendered.append(yaml.safe_load(env.from_string(copy["content"]).render(**context)))
    return rendered


def _stale_files(ansible_jinja_env, auth_provider: str) -> set[str]:
    env = ansible_jinja_env(REPO_ROOT)
    tasks = yaml.safe_load(TRAEFIK_TASKS.read_text())
    task = next(t for t in tasks if t["name"] == "Remove stale auth middleware files")
    check = env.compile_expression(task["when"].replace("\n", " "))
    return {item for item in task["loop"] if check(item=item, auth_provider=auth_provider)}


def _load_validator():
    spec = importlib.util.spec_from_file_location("validate_stack", VALIDATOR_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validator = _load_validator()


def _result(auth: dict, domain: str = DOMAIN, hosts: dict | None = None):
    stack = {
        "drayve_version": "0.1.0",
        "stack": {"name": "x", "domain": domain, "acme_email": "ops@example.org"},
        "auth": auth,
    }
    if hosts is not None:
        stack["hosts"] = hosts
    return validator.validate(stack)


def _errors(auth: dict, **kw) -> list[str]:
    return _result(auth, **kw)[0]


def _warnings(auth: dict, **kw) -> list[str]:
    return _result(auth, **kw)[1]


def _auth_with(**remote_over) -> dict:
    remote = {**REMOTE, **remote_over}
    return {"provider": "authentik_remote", "remote": {k: v for k, v in remote.items() if v is not None}}


# ---- schema ------------------------------------------------------------------


def test_schema_enum_has_authentik_remote():
    schema = yaml.safe_load(SCHEMA_PATH.read_text())
    assert "authentik_remote" in schema["properties"]["auth"]["properties"]["provider"]["enum"]


def test_schema_remote_has_cookie_domain():
    schema = yaml.safe_load(SCHEMA_PATH.read_text())
    remote = schema["properties"]["auth"]["properties"]["remote"]
    assert "cookie_domain" in remote["properties"]
    assert remote["additionalProperties"] is False


# ---- traefik middleware --------------------------------------------------------


# Every X-authentik-* name Authentik documents (header_authentication page: username, groups,
# entitlements, email, name, uid, meta-*) plus jwt and meta-jwks (set by the outpost, already
# in the local middleware's authResponseHeaders).
STRIP_HEADERS = [
    "X-authentik-username",
    "X-authentik-groups",
    "X-authentik-entitlements",
    "X-authentik-email",
    "X-authentik-name",
    "X-authentik-uid",
    "X-authentik-jwt",
    "X-authentik-meta-jwks",
    "X-authentik-meta-outpost",
    "X-authentik-meta-provider",
    "X-authentik-meta-app",
    "X-authentik-meta-version",
]


def _assert_strip_chain(mws: dict) -> dict:
    """`auth` is a chain: strip client X-authentik-* first, then forwardAuth. Returns forwardAuth."""
    assert mws["auth"]["chain"]["middlewares"] == ["auth-strip-authentik-headers", "auth-forward"]
    strip = mws["auth-strip-authentik-headers"]["headers"]["customRequestHeaders"]
    assert strip == {name: "" for name in STRIP_HEADERS}
    return mws["auth-forward"]["forwardAuth"]


def test_middleware_forward_auth_against_central_authentik(ansible_jinja_env):
    rendered = _auth_middleware_tasks("authentik_remote", ansible_jinja_env, auth=AUTH)
    assert len(rendered) == 1, f"{len(rendered)} auth middleware files rendered"
    fa = _assert_strip_chain(rendered[0]["http"]["middlewares"])
    assert fa["address"] == FWD_URL
    assert fa["trustForwardHeader"] is True
    assert fa["authResponseHeaders"] == HEADERS


def test_local_authentik_middleware_strips_client_headers(ansible_jinja_env):
    rendered = _auth_middleware_tasks("authentik", ansible_jinja_env, auth={"remote": REMOTE})
    assert len(rendered) == 1
    fa = _assert_strip_chain(rendered[0]["http"]["middlewares"])
    assert fa["address"] == "http://authentik-server:9000/outpost.goauthentik.io/auth/traefik"
    assert "X-authentik-jwt" in fa["authResponseHeaders"]


@pytest.mark.parametrize("provider", ["basic", "none"])
def test_basic_and_none_have_no_authentik_strip(ansible_jinja_env, provider):
    rendered = _auth_middleware_tasks(provider, ansible_jinja_env, auth={})
    assert "auth-strip-authentik-headers" not in json.dumps(rendered)


def test_authelia_remote_unaffected_by_authentik_task(ansible_jinja_env):
    rendered = _auth_middleware_tasks("authelia_remote", ansible_jinja_env, auth={"remote": REMOTE})
    assert len(rendered) == 1
    assert "auth-forward" in rendered[0]["http"]["middlewares"]


def test_stale_cleanup_for_authentik_remote(ansible_jinja_env):
    stale = _stale_files(ansible_jinja_env, "authentik_remote")
    assert "auth-authentik.yml" not in stale
    assert stale == {"auth-basic.yml", "auth-authelia.yml", "auth-none.yml"}


# ---- compose ---------------------------------------------------------------------


@pytest.fixture
def render_compose(ansible_jinja_env):
    env = ansible_jinja_env(COMPOSE_DIR)
    template = env.get_template("docker-compose.yml.j2")

    def _render(**overrides: object) -> dict:
        ctx = {
            "crowdsec_enabled": False,
            "auth_provider": "authentik_remote",
            "security": {},
            "monitoring_services": {"grafana": True},
            "drayve_domain": DOMAIN,
            "drayve_hosts": default_hosts(DOMAIN),
            "mem_traefik": "128m",
            "mem_grafana": "256m",
            "grafana_image": "grafana/grafana:12.3.6",
            "traefik_certresolver": "letsencrypt",
        }
        ctx.update(overrides)
        return yaml.safe_load(template.render(**ctx))

    return _render


def test_compose_has_no_authentik_or_authelia_service(render_compose):
    services = render_compose()["services"]
    assert not [s for s in services if s.startswith(("authentik", "authelia", "lldap"))], list(services)


def test_compose_routers_use_auth_middleware(render_compose):
    services = render_compose()["services"]
    for name, router in (("traefik", "dashboard"), ("landing", "landing"), ("grafana", "grafana")):
        assert f"traefik.http.routers.{router}.middlewares=auth@file" in services[name]["labels"], name


def test_compose_has_no_outpost_router(render_compose):
    labels = [l for s in render_compose()["services"].values() for l in s.get("labels", [])]
    assert not [l for l in labels if "outpost" in l], labels


# ---- landing page ------------------------------------------------------------------


@pytest.fixture
def render_landing(ansible_jinja_env):
    env = ansible_jinja_env(COMPOSE_DIR)
    template = env.get_template("landing.html.j2")

    def _render(**overrides: object) -> str:
        ctx = {"drayve_domain": DOMAIN, "monitoring_services": {}, "apps": [],
               "drayve_hosts": default_hosts(DOMAIN)}
        ctx.update(overrides)
        return template.render(**ctx)

    return _render


def test_landing_links_portal_when_set(render_landing):
    portal = "https://auth.stream.example.org"
    html = render_landing(
        auth_provider="authentik_remote", auth={"remote": {**REMOTE, "portal_url": portal}}
    )
    assert f'href="{portal}"' in html
    assert "Authentik" in html


def test_landing_without_portal_url_has_no_auth_section(render_landing):
    html = render_landing(auth_provider="authentik_remote", auth={"remote": REMOTE})
    assert "<h2>Auth</h2>" not in html


# ---- validator: valid configs ----------------------------------------------------------


def test_validator_accepts_valid_config():
    assert _errors(AUTH) == []


def test_validator_accepts_optional_portal_url():
    assert _errors(_auth_with(portal_url="https://auth.stream.example.org")) == []


def test_validator_accepts_cookie_domain_equal_to_site_domain():
    assert _errors(_auth_with(cookie_domain=DOMAIN), domain=DOMAIN) == []


def test_validator_accepts_host_overrides_below_cookie_domain():
    hosts = {"grafana": "g.stream.example.org", "landing": "stream.example.org"}
    assert _errors(AUTH, hosts=hosts) == []


def test_validator_no_admin_group_needed():
    assert not any("admin_group" in e for e in _errors(AUTH))


# ---- validator: required keys ---------------------------------------------------------


@pytest.mark.parametrize("missing", ["forward_auth_url", "cookie_domain"])
def test_validator_rejects_missing_key(missing):
    errors = _errors(_auth_with(**{missing: None}))
    assert any(f"auth.remote.{missing}" in e for e in errors), errors


def test_validator_rejects_missing_remote_block():
    errors = _errors({"provider": "authentik_remote"})
    assert any("auth.remote.forward_auth_url" in e for e in errors), errors
    assert any("auth.remote.cookie_domain" in e for e in errors), errors


def test_validator_rejects_unknown_remote_key():
    errors = _errors(_auth_with(cookie_domein="stream.example.org"))
    assert any("auth.remote.cookie_domein" in e for e in errors), errors


# ---- validator: forward_auth_url -------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://auth.stream.example.org/outpost.goauthentik.io/auth/traefik",
        "auth.stream.example.org/outpost.goauthentik.io/auth/traefik",
        "https://auth.stream.example.org/outpost.goauthentik.io/auth/traefik x",
        'https://auth.stream.example.org/outpost.goauthentik.io/auth/traefik"',
    ],
)
def test_validator_rejects_bad_scheme_or_chars(url):
    errors = _errors(_auth_with(forward_auth_url=url))
    assert any("forward_auth_url" in e and "https://" in e for e in errors), errors


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "/outpost.goauthentik.io/auth/nginx",
        "/outpost.goauthentik.io/auth/traefik/",
        "/outpost.goauthentik.io/start",
        "/api/authz/forward-auth",
    ],
)
def test_validator_rejects_wrong_path(path):
    errors = _errors(_auth_with(forward_auth_url="https://auth.stream.example.org" + path))
    assert any("/outpost.goauthentik.io/auth/traefik" in e for e in errors), errors


def test_validator_rejects_query_in_forward_auth_url():
    errors = _errors(_auth_with(forward_auth_url=FWD_URL + "?x=1"))
    assert any("forward_auth_url" in e and "query" in e for e in errors), errors


def test_validator_warns_when_authentik_host_outside_cookie_domain():
    warnings = _warnings(_auth_with(forward_auth_url="https://auth.other.org/outpost.goauthentik.io/auth/traefik"))
    assert any("forward_auth_url" in w and "cookie_domain" in w for w in warnings), warnings


def test_validator_no_warning_for_matching_authentik_host():
    assert _warnings(AUTH) == []


def test_validator_rejects_non_string_forward_auth_url():
    errors = _errors(_auth_with(forward_auth_url=["https://a"]))
    assert any("forward_auth_url" in e for e in errors), errors


# ---- validator: cookie_domain -----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "https://stream.example.org",
        ".stream.example.org",
        "stream.example.org:443",
        "stream.example.org/",
        "Stream.Example.org",
        "stream example.org",
        "org",
        "{{ x }}.org",
        "",
        42,
    ],
)
def test_validator_rejects_bad_cookie_domain(value):
    errors = _errors(_auth_with(cookie_domain=value), domain="stream.example.org")
    assert any("cookie_domain" in e for e in errors), (value, errors)


def test_validator_bad_cookie_domain_does_not_echo_template():
    errors = _errors(_auth_with(cookie_domain="{{ lookup('env','HOME') }}.org"))
    assert not any("lookup" in e for e in errors), errors


@pytest.mark.parametrize(
    "domain, hosts",
    [
        ("mon.other.org", None),
        ("evilstream.example.org", None),  # suffix without label boundary
        (DOMAIN, {"grafana": "grafana.other.org"}),
        (DOMAIN, {"traefik": "t.other.org"}),
        (DOMAIN, {"landing": "landing.other.org"}),
    ],
)
def test_validator_rejects_site_host_outside_cookie_domain(domain, hosts):
    errors = _errors(AUTH, domain=domain, hosts=hosts)
    assert any("cookie_domain" in e and "stream.example.org" in e for e in errors), errors


def test_validator_ignores_unused_auth_and_ldap_hosts():
    hosts = {"auth": "auth.elsewhere.net", "ldap": "ldap.elsewhere.net"}
    assert _errors(AUTH, hosts=hosts) == []


def test_validator_portal_url_must_be_https():
    errors = _errors(_auth_with(portal_url="http://auth.stream.example.org"))
    assert any("portal_url" in e and "https://" in e for e in errors), errors


# ---- validator: other providers untouched ----------------------------------------------------


@pytest.mark.parametrize("provider", ["basic", "none", "authelia"])
def test_other_providers_ignore_authentik_remote_checks(provider):
    errors = _errors({"provider": provider, "remote": {"cookie_domain": "Bad Value"}})
    assert not any("cookie_domain" in e for e in errors), errors


def test_authelia_remote_still_rejects_cookie_domain_key():
    """cookie_domain is an authentik_remote key; authelia_remote keeps its strict key set."""
    errors = _errors(
        {
            "provider": "authelia_remote",
            "remote": {
                "forward_auth_url": "https://auth.stream.example.org/api/authz/forward-auth",
                "portal_url": "https://auth.stream.example.org",
                "cookie_domain": "stream.example.org",
            },
        }
    )
    assert any("auth.remote.cookie_domain" in e for e in errors), errors


# ---- shared filter (ansible preflight entry point) ----------------------------------------------


def test_filter_checks_hosts_argument():
    drayve_auth = _load_filter()
    ok = drayve_auth.drayve_auth_errors(AUTH, ["traefik.stream.example.org"])
    bad = drayve_auth.drayve_auth_errors(AUTH, ["traefik.other.org"])
    assert ok == []
    assert any("traefik.other.org" in e for e in bad), bad


def test_filter_hosts_argument_is_optional():
    assert _load_filter().drayve_auth_errors(AUTH) == []


def _load_filter():
    path = REPO_ROOT / "ansible" / "playbooks" / "filter_plugins" / "drayve_auth.py"
    spec = importlib.util.spec_from_file_location("drayve_auth_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- ansible preflight ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ansible_available() -> None:
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not on PATH")


def _run_preflight(tmp_path: Path, domain: str = DOMAIN, **extra_vars: object):
    wrapper = tmp_path / "wrapper.yml"
    wrapper.write_text(
        textwrap.dedent(
            f"""\
            ---
            - name: auth preflight wrapper
              hosts: localhost
              connection: local
              gather_facts: false
              tasks:
                - ansible.builtin.import_tasks: {PREFLIGHT_TASKS}
            """
        )
    )
    cmd = ["ansible-playbook", "-i", "localhost,", str(wrapper), "-e", f"drayve_domain={domain}",
           "-e", json.dumps({"drayve_hosts": default_hosts(domain)})]
    if extra_vars:
        cmd += ["-e", json.dumps(extra_vars)]
    env = {"ANSIBLE_LOCALHOST_WARNING": "False", "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False"}
    return subprocess.run(cmd, capture_output=True, text=True, check=False, env={**os.environ, **env})


def test_preflight_passes_for_valid_config(ansible_available, tmp_path):
    r = _run_preflight(tmp_path, auth=AUTH)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("missing", ["forward_auth_url", "cookie_domain"])
def test_preflight_fails_for_missing_key(ansible_available, tmp_path, missing):
    r = _run_preflight(tmp_path, auth=_auth_with(**{missing: None}))
    assert r.returncode != 0, r.stdout
    assert f"auth.remote.{missing}" in r.stdout + r.stderr


def test_preflight_fails_for_non_https_url(ansible_available, tmp_path):
    r = _run_preflight(
        tmp_path,
        auth=_auth_with(forward_auth_url="http://auth.stream.example.org/outpost.goauthentik.io/auth/traefik"),
    )
    assert r.returncode != 0, r.stdout
    assert "https://" in r.stdout + r.stderr


def test_preflight_fails_for_wrong_path(ansible_available, tmp_path):
    r = _run_preflight(tmp_path, auth=_auth_with(forward_auth_url="https://auth.stream.example.org/"))
    assert r.returncode != 0, r.stdout
    assert "/outpost.goauthentik.io/auth/traefik" in r.stdout + r.stderr


def test_preflight_fails_for_site_host_outside_cookie_domain(ansible_available, tmp_path):
    r = _run_preflight(tmp_path, domain="mon.other.org", auth=AUTH)
    assert r.returncode != 0, r.stdout
    assert "cookie_domain" in r.stdout + r.stderr
