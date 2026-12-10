"""Tests for ``auth.provider: authentik_remote``.

A site without an Authentik of its own runs a proxy outpost container
(``authentik-outpost``) that connects to a central Authentik on another host
(``auth.remote.authentik_url``, token from the site's sops secrets). Traefik's
``auth@file`` forwardAuth asks that local outpost; the outpost path
``/outpost.goauthentik.io/`` (single-application callback) is routed to it on
every protected host. This works for sites under other domains than the
central Authentik, which a shared cookie domain could not serve.
Docs:
  https://docs.goauthentik.io/add-secure-apps/outposts/manual-deploy-docker-compose/
  https://docs.goauthentik.io/add-secure-apps/providers/proxy/server_traefik/

Covers:
  - Schema: provider enum, ``auth.remote.authentik_url`` (no cookie_domain / forward_auth_url).
  - Traefik role: forwardAuth middleware against the outpost, stale-file cleanup.
  - Compose: outpost container (image, env, token), outpost-path router.
  - Secrets plumbing: env.j2, secrets role, secrets template.
  - Landing page link.
  - Fail-early checks (scripts/validate-stack.py and the Ansible preflight
    ``ansible/tasks/auth_preflight.yml``): required key, https, origin only,
    old keys rejected.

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
SECRETS_ROLE = REPO_ROOT / "ansible" / "roles" / "secrets" / "tasks" / "main.yml"
SECRETS_TEMPLATE = REPO_ROOT / "scripts" / "secrets-template.sh"

DOMAIN = "mon.stream.example.org"
AUTHENTIK_URL = "https://auth.authbox.org"
OUTPOST_URL = "http://authentik-outpost:9000/outpost.goauthentik.io/auth/traefik"
REMOTE = {"authentik_url": AUTHENTIK_URL}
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


def test_schema_remote_has_authentik_url_and_no_cookie_domain():
    schema = yaml.safe_load(SCHEMA_PATH.read_text())
    remote = schema["properties"]["auth"]["properties"]["remote"]
    assert "authentik_url" in remote["properties"]
    assert "cookie_domain" not in remote["properties"]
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
    # Hyphen form and underscore form (WSGI/CGI backends treat `-` and `_` alike).
    assert strip == {name: "" for name in STRIP_HEADERS + [n.replace("-", "_") for n in STRIP_HEADERS]}
    return mws["auth-forward"]["forwardAuth"]


def test_middleware_forward_auth_against_site_outpost(ansible_jinja_env):
    rendered = _auth_middleware_tasks("authentik_remote", ansible_jinja_env, auth=AUTH)
    assert len(rendered) == 1, f"{len(rendered)} auth middleware files rendered"
    fa = _assert_strip_chain(rendered[0]["http"]["middlewares"])
    assert fa["address"] == OUTPOST_URL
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
    rendered = _auth_middleware_tasks(
        "authelia_remote", ansible_jinja_env, auth={"remote": {"forward_auth_url": "https://a.example.org/api/authz/forward-auth"}}
    )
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
            "auth": AUTH,
            "security": {},
            "monitoring_services": {"grafana": True},
            "drayve_domain": DOMAIN,
            "drayve_hosts": default_hosts(DOMAIN),
            "mem_traefik": "128m",
            "mem_grafana": "256m",
            "mem_authentik_outpost": "128m",
            "grafana_image": "grafana/grafana:12.3.6",
            "traefik_certresolver": "letsencrypt",
        }
        ctx.update(overrides)
        return yaml.safe_load(template.render(**ctx))

    return _render


def _outpost(compose: dict) -> dict:
    assert "authentik-outpost" in compose["services"], list(compose["services"])
    return compose["services"]["authentik-outpost"]


def test_compose_has_outpost_but_no_authentik_server_or_authelia(render_compose):
    services = render_compose()["services"]
    assert "authentik-outpost" in services
    assert not [s for s in services if s.startswith(("authentik-server", "authentik-worker", "authentik-db",
                                                     "authentik-redis", "authelia", "lldap"))], list(services)


def test_outpost_image_is_pinned_to_server_version(render_compose):
    svc = _outpost(render_compose())
    assert svc["image"] == "ghcr.io/goauthentik/proxy:2026.8.6"
    assert svc["container_name"] == "authentik-outpost"
    assert svc["restart"] == "unless-stopped"


def test_outpost_image_overridable(render_compose):
    svc = _outpost(render_compose(authentik_outpost_image="ghcr.io/goauthentik/proxy:2027.1.0"))
    assert svc["image"] == "ghcr.io/goauthentik/proxy:2027.1.0"


def test_outpost_env_points_at_central_authentik(render_compose):
    env = _outpost(render_compose())["environment"]
    assert f"AUTHENTIK_HOST={AUTHENTIK_URL}" in env
    assert "AUTHENTIK_INSECURE=false" in env
    # token comes from the .env file (sops secret), never inline
    assert "AUTHENTIK_TOKEN=${AUTHENTIK_OUTPOST_TOKEN}" in env


def test_outpost_publishes_no_ports(render_compose):
    assert "ports" not in _outpost(render_compose())


def test_outpost_router_routes_outpost_path_with_priority(render_compose):
    labels = _outpost(render_compose())["labels"]
    rule = next(l for l in labels if l.startswith("traefik.http.routers.authentik-outpost.rule="))
    assert "PathPrefix(`/outpost.goauthentik.io/`)" in rule
    # v3 syntax: anchored regex for sub-hosts + apex host, no v2 {name:regex} form
    assert "HostRegexp(`^[a-z0-9-]+\\.mon\\.stream\\.example\\.org$$`)" in rule
    assert "Host(`mon.stream.example.org`)" in rule
    assert "{subdomain" not in rule
    assert "traefik.http.routers.authentik-outpost.priority=5000" in labels
    assert "traefik.http.routers.authentik-outpost.service=authentik-outpost" in labels
    assert "traefik.http.services.authentik-outpost.loadbalancer.server.port=9000" in labels
    assert "traefik.enable=true" in labels
    # outpost path must answer without the auth middleware (it IS the auth endpoint)
    assert not [l for l in labels if "authentik-outpost.middlewares" in l]


def test_outpost_router_covers_hosts_outside_site_domain(render_compose):
    hosts = default_hosts(DOMAIN) | {"landing": "landing.elsewhere.net"}
    labels = _outpost(render_compose(drayve_hosts=hosts))["labels"]
    rule = next(l for l in labels if ".authentik-outpost.rule=" in l)
    assert "Host(`landing.elsewhere.net`)" in rule


def test_outpost_outranks_app_routers(render_compose):
    services = render_compose()["services"]
    labels = [l for s in services.values() for l in s.get("labels", [])]
    prios = [int(l.rsplit("=", 1)[1]) for l in labels if l.endswith(tuple("0123456789")) and ".priority=" in l]
    assert max(prios) == 5000


def test_compose_routers_use_auth_middleware(render_compose):
    services = render_compose()["services"]
    for name, router in (("traefik", "dashboard"), ("landing", "landing"), ("grafana", "grafana")):
        assert f"traefik.http.routers.{router}.middlewares=auth@file" in services[name]["labels"], name


def test_other_providers_have_no_outpost_container(render_compose):
    for provider in ("basic", "none"):
        services = render_compose(auth_provider=provider, auth={})["services"]
        assert "authentik-outpost" not in services, provider


# ---- secrets plumbing ---------------------------------------------------------------


def test_env_template_emits_outpost_token(ansible_jinja_env):
    env = ansible_jinja_env(COMPOSE_DIR)
    out = env.get_template("env.j2").render(authentik_outpost_token="tok-123")
    assert "AUTHENTIK_OUTPOST_TOKEN=tok-123" in out.splitlines()


def test_secrets_role_maps_outpost_token():
    tasks = yaml.safe_load(SECRETS_ROLE.read_text())
    task = next(t for t in tasks if t["name"] == "Set secret variables")
    assert "authentik_outpost_token" in task["ansible.builtin.set_fact"]


def test_secrets_template_lists_outpost_token():
    text = SECRETS_TEMPLATE.read_text()
    assert "authentik_outpost_token" in text
    assert "authentik_remote" in text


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
    portal = "https://auth.authbox.org"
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
    assert _warnings(AUTH) == []


def test_validator_accepts_optional_portal_url():
    assert _errors(_auth_with(portal_url="https://auth.authbox.org")) == []


def test_validator_accepts_site_under_a_different_domain_than_authentik():
    """The point of the outpost: no shared cookie domain needed."""
    assert _errors(AUTH, domain="x.buckbeak.ewaldshof.de") == []
    hosts = {"grafana": "g.other.org", "landing": "landing.other.net"}
    assert _errors(AUTH, hosts=hosts) == []


@pytest.mark.parametrize("url", [AUTHENTIK_URL, AUTHENTIK_URL + "/", "https://auth.authbox.org:9443"])
def test_validator_accepts_origin_forms(url):
    assert _errors(_auth_with(authentik_url=url)) == []


def test_validator_no_admin_group_needed():
    assert not any("admin_group" in e for e in _errors(AUTH))


# ---- validator: required key ---------------------------------------------------------


def test_validator_rejects_missing_authentik_url():
    errors = _errors(_auth_with(authentik_url=None))
    assert any("auth.remote.authentik_url" in e for e in errors), errors


def test_validator_rejects_missing_remote_block():
    errors = _errors({"provider": "authentik_remote"})
    assert any("auth.remote.authentik_url" in e for e in errors), errors


def test_validator_rejects_unknown_remote_key():
    errors = _errors(_auth_with(authentik_ulr=AUTHENTIK_URL))
    assert any("auth.remote.authentik_ulr" in e for e in errors), errors


@pytest.mark.parametrize("old", ["forward_auth_url", "cookie_domain"])
def test_validator_rejects_old_domain_mode_keys(old):
    errors = _errors(_auth_with(**{old: "stream.example.org"}))
    hit = [e for e in errors if f"auth.remote.{old}" in e]
    assert hit, errors
    assert "authentik_url" in hit[0], hit


# ---- validator: authentik_url -------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://auth.authbox.org",
        "auth.authbox.org",
        "https://auth.authbox.org x",
        'https://auth.authbox.org"',
        "https://auth.authbox.org'",
        "https://",
    ],
)
def test_validator_rejects_bad_scheme_or_chars(url):
    errors = _errors(_auth_with(authentik_url=url))
    assert any("authentik_url" in e and "https://" in e for e in errors), errors


@pytest.mark.parametrize(
    "url",
    [
        "https://auth.authbox.org/outpost.goauthentik.io/auth/traefik",
        "https://auth.authbox.org/if/flow/x",
        "https://auth.authbox.org?x=1",
        "https://auth.authbox.org/#frag",
    ],
)
def test_validator_rejects_path_query_fragment(url):
    errors = _errors(_auth_with(authentik_url=url))
    assert any("authentik_url" in e and "origin" in e for e in errors), errors


def test_validator_rejects_non_string_authentik_url():
    errors = _errors(_auth_with(authentik_url=["https://a"]))
    assert any("authentik_url" in e for e in errors), errors


def test_validator_template_syntax_in_url_rejected_without_echo():
    errors = _errors(_auth_with(authentik_url="https://{{lookup(HOME)}}.org"))
    assert any("authentik_url" in e and "template" in e for e in errors), errors
    assert not any("lookup" in e for e in errors), errors


def test_validator_portal_url_must_be_https():
    errors = _errors(_auth_with(portal_url="http://auth.authbox.org"))
    assert any("portal_url" in e and "https://" in e for e in errors), errors


# ---- validator: other providers untouched ----------------------------------------------------


@pytest.mark.parametrize("provider", ["basic", "none", "authelia"])
def test_other_providers_ignore_authentik_remote_checks(provider):
    errors = _errors({"provider": provider, "remote": {"authentik_url": "nonsense"}})
    assert not any("authentik_url" in e for e in errors), errors


def test_authelia_remote_still_rejects_authentik_keys():
    errors = _errors(
        {
            "provider": "authelia_remote",
            "remote": {
                "forward_auth_url": "https://auth.stream.example.org/api/authz/forward-auth",
                "portal_url": "https://auth.stream.example.org",
                "authentik_url": AUTHENTIK_URL,
            },
        }
    )
    assert any("auth.remote.authentik_url" in e for e in errors), errors


# ---- shared filter (ansible preflight entry point) ----------------------------------------------


def test_filter_flags_missing_url():
    drayve_auth = _load_filter()
    assert drayve_auth.drayve_auth_errors(AUTH) == []
    assert drayve_auth.drayve_auth_errors({"provider": "authentik_remote"})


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


def test_preflight_passes_for_site_under_other_domain(ansible_available, tmp_path):
    r = _run_preflight(tmp_path, domain="mon.other.org", auth=AUTH)
    assert r.returncode == 0, r.stdout + r.stderr


def test_preflight_fails_for_missing_url(ansible_available, tmp_path):
    r = _run_preflight(tmp_path, auth=_auth_with(authentik_url=None))
    assert r.returncode != 0, r.stdout
    assert "auth.remote.authentik_url" in r.stdout + r.stderr


def test_preflight_fails_for_non_https_url(ansible_available, tmp_path):
    r = _run_preflight(tmp_path, auth=_auth_with(authentik_url="http://auth.authbox.org"))
    assert r.returncode != 0, r.stdout
    assert "https://" in r.stdout + r.stderr


@pytest.mark.parametrize("old", ["forward_auth_url", "cookie_domain"])
def test_preflight_fails_for_old_keys(ansible_available, tmp_path, old):
    r = _run_preflight(tmp_path, auth=_auth_with(**{old: "x.example.org"}))
    assert r.returncode != 0, r.stdout
    assert f"auth.remote.{old}" in r.stdout + r.stderr


# ---- secrets role: outpost token is required ---------------------------------------
# The real ``roles/secrets`` runs against a plaintext secrets.yml (quickstart shape).


def _run_secrets_role(tmp_path, provider, secrets_body):
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not on PATH")
    host = "myhost"
    deploy = tmp_path / "site" / "deploy" / host
    deploy.mkdir(parents=True)
    if secrets_body is not None:
        (deploy / "secrets.yml").write_text(secrets_body)
    play = tmp_path / "play.yml"
    play.write_text(
        "---\n- hosts: all\n  connection: local\n  gather_facts: false\n  roles:\n    - secrets\n"
    )
    env = {**os.environ, "ANSIBLE_ROLES_PATH": str(REPO_ROOT / "ansible" / "roles")}
    return subprocess.run(
        [
            "ansible-playbook",
            "-i",
            f"{host},",
            str(play),
            "-e",
            f"ops_secrets_root={tmp_path / 'site'}",
            "-e",
            json.dumps({"auth": {"provider": provider}}),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


@pytest.mark.parametrize(
    "body",
    [None, "lldap_jwt_secret: x\n", 'authentik_outpost_token: ""\n', 'authentik_outpost_token: "   "\n'],
    ids=["no-file", "key-missing", "empty", "whitespace"],
)
def test_secrets_role_requires_outpost_token(tmp_path, body):
    result = _run_secrets_role(tmp_path, "authentik_remote", body)
    combined = result.stdout + result.stderr
    assert result.returncode != 0, combined
    assert "authentik_outpost_token" in combined, combined


def test_secrets_role_accepts_outpost_token(tmp_path):
    result = _run_secrets_role(tmp_path, "authentik_remote", "authentik_outpost_token: tok-123\n")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("provider", ["basic", "authentik", "authelia_remote"])
def test_secrets_role_ignores_outpost_token_for_other_providers(tmp_path, provider):
    result = _run_secrets_role(tmp_path, provider, "lldap_jwt_secret: x\n")
    assert result.returncode == 0, result.stdout + result.stderr
