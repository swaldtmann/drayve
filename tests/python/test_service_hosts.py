"""Configurable hostnames of the built-in services (``hosts:`` in stack.yaml).

The built-in services (auth, grafana, traefik, ldap, landing) used to live on
hard-wired ``<service>.<drayve_domain>`` names. ``hosts:`` in stack.yaml now
overrides each of them; the default stays ``<service>.<stack.domain>``.

One place derives the names (``drayve_hosts`` in
``ansible/vars/drayve_hosts.yml``), everything else reads it.

Covers:
  - regression guard: no ``<service>.{{ drayve_domain }}`` (or the same name
    built by concatenation / f-string) is left in ansible/, scripts/, config/
  - ``drayve_hosts`` resolves default and override (real Ansible templating)
  - compose template, authentik bootstrap and the stack validator honour it
  - stack.schema.yaml carries the ``hosts`` block with a hostname pattern

Run: ``pytest tests/python/test_service_hosts.py``
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from test_authentik_round2 import BASE_VARS

REPO_ROOT = Path(__file__).resolve().parents[2]
VARS_FILE = REPO_ROOT / "ansible" / "vars" / "drayve_hosts.yml"
COMPOSE_DIR = REPO_ROOT / "ansible" / "templates"
BOOTSTRAP_DIR = REPO_ROOT / "ansible" / "roles" / "authentik" / "templates"
VALIDATOR = REPO_ROOT / "scripts" / "validate-stack.py"
SCHEMA = REPO_ROOT / "config" / "stack.schema.yaml"

SERVICES = ("auth", "grafana", "traefik", "ldap")

# --- 1. Regression guard ------------------------------------------------------

# The one file allowed to spell the default: it IS the derivation.
ALLOWED = {VARS_FILE}
SCANNED_DIRS = ("ansible", "scripts", "config")
SCANNED_SUFFIXES = {".j2", ".yml", ".yaml", ".py", ".sh", ".mk", ".html", ".md"}

_svc = "|".join(SERVICES)
HARDCODED = [
    # auth.{{ drayve_domain }}
    re.compile(rf"\b(?:{_svc})\.\{{\{{\s*drayve_domain\b"),
    # 'auth.' ~ drayve_domain  /  'grafana.' + drayve_domain
    re.compile(rf"""['"](?:https://)?(?:{_svc})\.['"]\s*[~+]\s*drayve_domain\b"""),
    # f"https://auth.{DOMAIN}" / f"auth.{domain}" in Python
    re.compile(rf"""\b(?:{_svc})\.\{{\s*(?:DOMAIN|domain|drayve_domain)\s*\}}"""),
]


def _scan() -> list[str]:
    hits = []
    for top in SCANNED_DIRS:
        for path in sorted((REPO_ROOT / top).rglob("*")):
            if not path.is_file() or path.suffix not in SCANNED_SUFFIXES:
                continue
            if path in ALLOWED or "__pycache__" in path.parts:
                continue
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if any(rx.search(line) for rx in HARDCODED):
                    hits.append(f"{path.relative_to(REPO_ROOT)}:{n}: {line.strip()[:120]}")
    return hits


def test_no_hardcoded_service_hostnames_left():
    hits = _scan()
    assert not hits, (
        "service hostnames must come from drayve_hosts (ansible/vars/drayve_hosts.yml), "
        "not be rebuilt from drayve_domain:\n  " + "\n  ".join(hits)
    )


def test_guard_patterns_catch_the_known_forms():
    """The guard itself must not be blind: every historical spelling matches."""
    samples = [
        "Host(`auth.{{ drayve_domain }}`)",
        "https://grafana.{{drayve_domain}}/login",
        "{{ auth.portal_url | default('https://auth.' ~ drayve_domain, true) }}",
        "default('https://grafana.' + drayve_domain)",
        'host = f"https://auth.{DOMAIN}"',
        'f"https://traefik.{domain}"',
    ]
    for s in samples:
        assert any(rx.search(s) for rx in HARDCODED), s


# --- 2. drayve_hosts resolution (real Ansible templating) ---------------------


@pytest.fixture(scope="module")
def ansible_available() -> None:
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not on PATH")


def resolve_hosts(tmp_path: Path, extra: dict) -> dict:
    """Run the real group_vars file through Ansible and return ``drayve_hosts``."""
    play = tmp_path / "wrapper.yml"
    play.write_text(
        textwrap.dedent(
            f"""\
            ---
            - hosts: localhost
              connection: local
              gather_facts: false
              vars_files:
                - {VARS_FILE}
              tasks:
                - ansible.builtin.debug:
                    msg: "RESULT {{{{ drayve_hosts | to_json }}}}"
            """
        )
    )
    extra_file = tmp_path / "extra.json"
    extra_file.write_text(json.dumps(extra))
    proc = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(play), "-e", f"@{extra_file}"],
        capture_output=True, text=True, cwd=tmp_path,
    )
    out = proc.stdout.replace("\\", "")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    m = re.search(r"RESULT (\{.*?\})\"?\s*$", out, re.M)
    assert m, out
    return json.loads(m.group(1))


def test_default_hosts_follow_domain(ansible_available, tmp_path):
    hosts = resolve_hosts(tmp_path, {"drayve_domain": "lancre.example.org"})
    assert hosts == {
        "auth": "auth.lancre.example.org",
        "grafana": "grafana.lancre.example.org",
        "traefik": "traefik.lancre.example.org",
        "ldap": "ldap.lancre.example.org",
        "landing": "lancre.example.org",  # historical default: the apex
    }


def test_override_replaces_only_the_named_host(ansible_available, tmp_path):
    hosts = resolve_hosts(
        tmp_path,
        {"drayve_domain": "lancre.example.org", "hosts": {"auth": "auth.example.net"}},
    )
    assert hosts["auth"] == "auth.example.net"
    assert hosts["grafana"] == "grafana.lancre.example.org"
    assert hosts["ldap"] == "ldap.lancre.example.org"


def test_empty_override_falls_back_to_default(ansible_available, tmp_path):
    hosts = resolve_hosts(
        tmp_path, {"drayve_domain": "lancre.example.org", "hosts": {"auth": ""}}
    )
    assert hosts["auth"] == "auth.lancre.example.org"


def test_landing_keeps_legacy_services_landing_domain(ansible_available, tmp_path):
    hosts = resolve_hosts(
        tmp_path,
        {"drayve_domain": "lancre.example.org",
         "services": {"landing": {"domain": "dash.example.org"}}},
    )
    assert hosts["landing"] == "dash.example.org"


def test_hosts_landing_beats_services_landing_domain(ansible_available, tmp_path):
    hosts = resolve_hosts(
        tmp_path,
        {"drayve_domain": "lancre.example.org",
         "hosts": {"landing": "start.example.org"},
         "services": {"landing": {"domain": "dash.example.org"}}},
    )
    assert hosts["landing"] == "start.example.org"


# --- 3. Consumers honour drayve_hosts -----------------------------------------

DOMAIN = "lancre.example.de"
OVERRIDDEN = {
    "auth": "auth.example.org",
    "grafana": "metrics.example.org",
    "traefik": "tr.example.org",
    "ldap": "dir.example.org",
    "landing": "start.example.org",
}
DEFAULTED = {
    "auth": f"auth.{DOMAIN}",
    "grafana": f"grafana.{DOMAIN}",
    "traefik": f"traefik.{DOMAIN}",
    "ldap": f"ldap.{DOMAIN}",
    "landing": DOMAIN,
}


@pytest.fixture
def render_compose(ansible_jinja_env):
    env = ansible_jinja_env(COMPOSE_DIR)
    template = env.get_template("docker-compose.yml.j2")

    def _render(hosts: dict, **overrides: object) -> str:
        ctx = {
            "crowdsec_enabled": False,
            "auth_provider": "authentik",
            "security": {},
            "monitoring_services": {"grafana": True},
            "drayve_domain": DOMAIN,
            "drayve_hosts": hosts,
            "mem_traefik": "128m",
            "mem_grafana": "256m",
            "mem_authelia": "128m",
            "grafana_image": "grafana/grafana:12.4.12",
            "traefik_certresolver": "letsencrypt",
            "auth_lldap": True,
        }
        ctx.update(overrides)
        return template.render(**ctx)

    return _render


def test_compose_uses_overridden_hosts(render_compose):
    out = render_compose(OVERRIDDEN)
    assert "routers.authentik.rule=Host(`auth.example.org`)" in out
    assert "routers.grafana.rule=Host(`metrics.example.org`)" in out
    assert "routers.dashboard.rule=Host(`tr.example.org`)" in out
    assert "routers.lldap.rule=Host(`dir.example.org`)" in out
    assert "https://auth.example.org/application/o/authorize/" in out
    assert "https://metrics.example.org" in out
    assert f"auth.{DOMAIN}" not in out
    assert f"grafana.{DOMAIN}" not in out
    assert f"traefik.{DOMAIN}" not in out
    assert f"ldap.{DOMAIN}" not in out


def test_compose_default_hosts_unchanged(render_compose):
    out = render_compose(DEFAULTED)
    assert f"routers.authentik.rule=Host(`auth.{DOMAIN}`)" in out
    assert f"routers.grafana.rule=Host(`grafana.{DOMAIN}`)" in out
    assert f"routers.dashboard.rule=Host(`traefik.{DOMAIN}`)" in out
    assert f"routers.lldap.rule=Host(`ldap.{DOMAIN}`)" in out


def test_authelia_portal_default_follows_hosts_auth(render_compose):
    out = render_compose(OVERRIDDEN, auth_provider="authelia")
    assert "routers.authelia.rule=Host(`auth.example.org`)" in out
    assert f"auth.{DOMAIN}" not in out


def _load_bootstrap(ansible_jinja_env, tmp_path, hosts):
    env = ansible_jinja_env(BOOTSTRAP_DIR)
    env.filters["ternary"] = lambda cond, yes, no=None: yes if cond else no
    rendered = env.get_template("bootstrap.py.j2").render(
        **{**BASE_VARS,
           "drayve_domain": DOMAIN,
           "drayve_hosts": hosts,
           "authentik_landing_domain": hosts["landing"],
           "authentik_ldap_enabled": False}
    )
    path = tmp_path / "bootstrap_rendered.py"
    path.write_text(rendered)
    spec = importlib.util.spec_from_file_location("bootstrap_rendered_hosts", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Api:
    def __init__(self):
        self.patches = []

    def get(self, path):
        return {"config": {}}

    def patch(self, path, data):
        self.patches.append((path, data))
        return {}


@pytest.mark.parametrize("hosts,auth_host", [(OVERRIDDEN, "auth.example.org"),
                                              (DEFAULTED, f"auth.{DOMAIN}")])
def test_bootstrap_outpost_host_follows_hosts_auth(ansible_jinja_env, tmp_path, hosts, auth_host):
    b = _load_bootstrap(ansible_jinja_env, tmp_path, hosts)
    api = _Api()
    b.ensure_outpost_host(api, "pk1")
    assert api.patches[0][1]["config"]["authentik_host"] == f"https://{auth_host}"


@pytest.mark.parametrize("hosts", [OVERRIDDEN, DEFAULTED])
def test_bootstrap_grafana_redirect_uses_hosts_grafana(ansible_jinja_env, tmp_path, monkeypatch, hosts):
    b = _load_bootstrap(ansible_jinja_env, tmp_path, hosts)
    seen = {}
    monkeypatch.setattr(b, "get_container_ip", lambda n: "127.0.0.1")
    monkeypatch.setattr(b, "wait_for_ready", lambda *a, **k: None)
    monkeypatch.setattr(b, "ensure_api_token", lambda: "tok")
    monkeypatch.setattr(b, "AuthentikAPI", lambda base, tok: _Api())
    monkeypatch.setattr(b, "wait_for_flows", lambda api: ("af", "if"))
    monkeypatch.setattr(b, "get_embedded_outpost", lambda api: None)
    monkeypatch.setattr(b, "ensure_proxy_provider",
                        lambda api, name, host, a, i: seen.setdefault(name, host) and 1)
    monkeypatch.setattr(b, "ensure_application", lambda *a, **k: None)
    monkeypatch.setattr(b, "assign_to_outpost", lambda *a, **k: None)
    monkeypatch.setattr(b, "ensure_oauth2_provider",
                        lambda api, name, slug, secret, redirect, *a, **k: seen.setdefault("redirect", redirect) and 1)
    monkeypatch.setattr(b, "get_oauth2_scope_mappings", lambda a: ["s"])
    monkeypatch.setattr(b, "ensure_admin_group", lambda *a, **k: "grp")
    monkeypatch.setattr(b, "ensure_group_binding", lambda *a, **k: None)
    monkeypatch.setattr(b, "ensure_admin_mfa", lambda *a, **k: None)  # see test_authentik_admin_mfa.py
    b.main()
    assert seen["redirect"] == f"https://{hosts['grafana']}/login/generic_oauth"
    assert seen["traefik-dashboard"] == f"https://{hosts['traefik']}"
    assert seen["landing"] == f"https://{hosts['landing']}"


# --- 4. Validator + schema ----------------------------------------------------


def _validate(tmp_path: Path, **extra) -> subprocess.CompletedProcess[str]:
    cfg = {
        "drayve_version": "0.1.0",
        "stack": {"name": "demo", "domain": "lancre.example.de", "acme_email": "ops@example.org"},
        **extra,
    }
    f = tmp_path / "stack.yaml"
    f.write_text(yaml.safe_dump(cfg))
    return subprocess.run([sys.executable, str(VALIDATOR), str(f)],
                          capture_output=True, text=True, cwd=REPO_ROOT)


def test_validator_accepts_hosts_override(tmp_path):
    r = _validate(tmp_path, hosts={"auth": "auth.example.org"})
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("bad", ["https://auth.example.org", "auth.example.org/x",
                                 "Auth.Example.org", "auth example.org", "-x.example.org",
                                 "auth..example.org", "auth.example.org:8443"])
def test_validator_rejects_bad_hostname(tmp_path, bad):
    r = _validate(tmp_path, hosts={"auth": bad})
    assert r.returncode != 0
    assert "hosts.auth" in r.stdout + r.stderr


def test_validator_rejects_unknown_host_key(tmp_path):
    r = _validate(tmp_path, hosts={"wiki": "wiki.example.org"})
    assert r.returncode != 0
    assert "hosts.wiki" in r.stdout + r.stderr


def test_validator_portal_check_uses_hosts_auth(tmp_path):
    """authelia: the portal host (now hosts.auth) must sit under the cookie domain."""
    r = _validate(tmp_path, hosts={"auth": "auth.example.org"},
                  auth={"provider": "authelia", "cookie_domain": "lancre.example.de"})
    assert r.returncode != 0
    assert "auth.example.org" in r.stdout + r.stderr
    # no cookie_domain at all: the default (stack.domain) must not silently pass
    bare = _validate(tmp_path, hosts={"auth": "auth.example.org"}, auth={"provider": "authelia"})
    assert bare.returncode != 0
    ok = _validate(tmp_path, hosts={"auth": "auth.example.org"},
                   auth={"provider": "authelia", "cookie_domain": "example.org"})
    assert ok.returncode == 0, ok.stdout + ok.stderr


def test_schema_declares_hosts_block():
    props = yaml.safe_load(SCHEMA.read_text())["properties"]
    assert "hosts" in props
    hosts = props["hosts"]
    assert set(hosts["properties"]) == {"auth", "grafana", "traefik", "ldap", "landing"}
    assert hosts.get("additionalProperties") is False
    for spec in hosts["properties"].values():
        assert "pattern" in spec


def test_outpost_router_covers_hosts_outside_the_domain(render_compose):
    """Landing/traefik protected by Authentik need the outpost path on their own host."""
    out = render_compose(OVERRIDDEN)
    rule = next(l for l in out.splitlines() if "routers.authentik-outpost.rule" in l)
    assert "Host(`tr.example.org`)" in rule
    assert "Host(`start.example.org`)" in rule
    default_rule = next(
        l for l in render_compose(DEFAULTED).splitlines() if "routers.authentik-outpost.rule" in l
    )
    # defaults: only the apex Host() (landing) is on top of the subdomain regexp
    assert default_rule.count("Host(`") == 1 and f"Host(`{DOMAIN}`)" in default_rule


def _outpost_rule_and_priority(out: str) -> tuple[str, str | None]:
    """Rule as Traefik sees it (compose turns ``$$`` into ``$``) and the priority label."""
    labels = [l for l in yaml.safe_load(out)["services"]["authentik-server"]["labels"]
              if "routers.authentik-outpost." in l]
    rule = next(l for l in labels if ".rule=" in l).split(".rule=", 1)[1]
    prio = next((l.split("=", 1)[1] for l in labels if ".priority=" in l), None)
    return rule.replace("$$", "$"), prio


def _regexp_of(rule: str) -> str:
    import re
    m = re.search(r"HostRegexp\(`([^`]+)`\)", rule)
    assert m, rule
    return m.group(1)


def test_outpost_router_rule_is_traefik_v3_syntax(render_compose):
    """v3 takes a Go regex: the v2 `{name:regex}` form matches nothing (Eule F05)."""
    rule, _ = _outpost_rule_and_priority(render_compose(DEFAULTED))
    assert "{subdomain:" not in rule
    rx = _regexp_of(rule)
    assert rx.startswith("^") and rx.endswith("$")
    assert "lancre\\.example\\.de" in rx  # dots escaped


def test_outpost_router_regexp_matches_only_the_zone(render_compose):
    import re
    rule, _ = _outpost_rule_and_priority(render_compose(DEFAULTED))
    rx = re.compile(_regexp_of(rule))
    for ok in (f"grafana.{DOMAIN}", f"a-b1.{DOMAIN}"):
        assert rx.search(ok), ok
    for bad in (f"evil.{DOMAIN}.attacker.com", "grafana.lancreXexampleXde", f"x.y.{DOMAIN}",
                f"evil{DOMAIN}", f".{DOMAIN}"):
        assert not rx.search(bad), bad
    assert f"Host(`{DOMAIN}`)" in rule  # apex (landing) is covered too
    assert "PathPrefix(`/outpost.goauthentik.io/`)" in rule


def test_outpost_router_outranks_app_routers(render_compose):
    _, prio = _outpost_rule_and_priority(render_compose(DEFAULTED))
    assert prio is not None and int(prio) >= 5000
