"""Tests for the optional Traefik LAN settings.

Five Ansible variables, all default-off (an unset stack renders exactly as before):

  traefik_access_log_drop_client_ip   bool      access log without client address
  traefik_access_log_drop_request_path bool     access log without RequestPath (query string)
  traefik_bind_address                string    publish 80/443 on one host IP only
  traefik_entrypoint_allowlist        list CIDR ipAllowList in front of websecure
  traefik_extra_entrypoints           list      additional, separately bound entrypoints

Covers: byte-identical default render (against frozen copies of the templates as
they were before the feature), the fragment each variable adds to the static
config / compose file / dynamic middleware file, and the fail-closed validation.

Run: ``pytest tests/python/test_traefik_lan_entrypoints.py``
"""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader

from hosts_ctx import default_hosts

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
TRAEFIK_TPL = REPO_ROOT / "config" / "traefik" / "traefik.yml.j2"
COMPOSE_TPL = REPO_ROOT / "ansible" / "templates" / "docker-compose.yml.j2"
ROLE = REPO_ROOT / "ansible" / "roles" / "traefik"
ALLOWLIST_TPL = ROLE / "templates" / "entrypoint-allowlists.yml.j2"
VALIDATE_TASKS = ROLE / "tasks" / "entrypoints_validate.yml"
PRE_TRAEFIK = (FIXTURES / "traefik.yml.j2.pre-lan").read_text()
PRE_COMPOSE = (FIXTURES / "docker-compose.yml.j2.pre-lan").read_text()

LAN = {
    "name": "lan",
    "host_ip": "10.0.0.5",
    "host_port": 8443,
    "container_port": 8443,
    "allowlist": ["10.0.0.0/8", "192.168.1.0/24"],
}


def _traefik(source: str | None = None, **ctx: object) -> str:
    env = Environment(
        loader=FileSystemLoader(TRAEFIK_TPL.parent),
        keep_trailing_newline=True,
        trim_blocks=True,  # Ansible's template module default
    )
    tpl = env.from_string(source) if source is not None else env.get_template(TRAEFIK_TPL.name)
    return tpl.render(**{"acme_email": "ops@example.com", "crowdsec_enabled": True, **ctx})


def _compose(ansible_jinja_env, source: str | None = None, **ctx: object) -> str:
    env = ansible_jinja_env(COMPOSE_TPL.parent)
    env.trim_blocks = True  # Ansible's template module default
    tpl = env.from_string(source) if source is not None else env.get_template(COMPOSE_TPL.name)
    base = {
        "crowdsec_enabled": False,
        "auth_provider": "authentik",
        "security": {},
        "monitoring_services": {"grafana": True},
        "drayve_domain": "example.com",
        "drayve_hosts": default_hosts("example.com"),
        "mem_traefik": "128m",
        "mem_grafana": "256m",
        "grafana_image": "grafana/grafana:12.4.12",
        "traefik_certresolver": "letsencrypt",
        "auth_lldap": True,
    }
    base.update(ctx)
    return tpl.render(**base)


def _ep(cfg_text: str, name: str) -> dict:
    return yaml.safe_load(cfg_text)["entryPoints"][name]


def _ports(compose_text: str) -> list[str]:
    return yaml.safe_load(compose_text)["services"]["traefik"]["ports"]


# ---- 1) Regression: defaults render byte-identical ----

@pytest.mark.parametrize("crowdsec", [True, False])
@pytest.mark.parametrize("clacks", [True, False])
def test_traefik_default_byte_identical(crowdsec, clacks):
    ctx = {"crowdsec_enabled": crowdsec, "clacks_enabled": clacks}
    explicit = dict(
        ctx,
        traefik_access_log_drop_client_ip=False,
        traefik_access_log_drop_request_path=False,
        traefik_entrypoint_allowlist=[],
        traefik_extra_entrypoints=[],
    )
    old = _traefik(PRE_TRAEFIK, **ctx)
    ctx["traefik_max_header_bytes"] = explicit["traefik_max_header_bytes"] = 0  # on by default
    assert _traefik(**ctx) == old
    assert _traefik(**explicit) == old


def test_compose_default_byte_identical(ansible_jinja_env):
    old = _compose(ansible_jinja_env, PRE_COMPOSE)
    assert _compose(ansible_jinja_env) == old
    assert (
        _compose(ansible_jinja_env, traefik_bind_address="", traefik_extra_entrypoints=[]) == old
    )
    assert _ports(old) == ["80:80", "443:443"]


# ---- 2) traefik_access_log_drop_client_ip ----

def test_access_log_default_has_no_fields_block():
    assert "fields" not in yaml.safe_load(_traefik())["accessLog"]


def test_access_log_drop_client_ip():
    al = yaml.safe_load(_traefik(traefik_access_log_drop_client_ip=True))["accessLog"]
    assert al["filePath"] == "/var/log/traefik/access.log"
    assert al["bufferingSize"] == 100
    assert al["fields"]["names"] == {
        "ClientHost": "drop",
        "ClientAddr": "drop",
        "ClientUsername": "drop",
    }
    assert al["fields"]["headers"] == {"defaultMode": "drop"}


@pytest.mark.parametrize("drop_ip", [True, False])
@pytest.mark.parametrize("drop_path", [True, False])
def test_access_log_drop_request_path_combinations(drop_ip, drop_path):
    text = _traefik(
        traefik_access_log_drop_client_ip=drop_ip,
        traefik_access_log_drop_request_path=drop_path,
    )
    assert text.count("\n  fields:") == (1 if (drop_ip or drop_path) else 0)
    al = yaml.safe_load(text)["accessLog"]
    assert al["filePath"] == "/var/log/traefik/access.log"
    if not (drop_ip or drop_path):
        assert "fields" not in al
        return
    names = al["fields"]["names"]
    assert names, "names must not be empty"
    assert al["fields"]["defaultMode"] == "keep"
    assert (names.get("RequestPath") == "drop") is drop_path
    assert ("RequestPath" in names) is drop_path
    ip = {"ClientHost": "drop", "ClientAddr": "drop", "ClientUsername": "drop"}
    assert ({k: names[k] for k in ip if k in names} == ip) is drop_ip
    assert (al["fields"].get("headers") == {"defaultMode": "drop"}) is drop_ip
    assert set(names) == (set(ip) if drop_ip else set()) | ({"RequestPath"} if drop_path else set())


# ---- 3) traefik_bind_address ----

def test_bind_address_prefixes_both_ports(ansible_jinja_env):
    out = _compose(ansible_jinja_env, traefik_bind_address="10.0.0.5")
    assert _ports(out) == ["10.0.0.5:80:80", "10.0.0.5:443:443"]


# ---- 4) traefik_entrypoint_allowlist ----

@pytest.mark.parametrize("crowdsec,clacks,expected", [
    (True, True, ["entrypoint-allowlist@file", "crowdsec@file", "clacks@file"]),
    (True, False, ["entrypoint-allowlist@file", "crowdsec@file"]),
    (False, True, ["entrypoint-allowlist@file", "clacks@file"]),
    (False, False, ["entrypoint-allowlist@file"]),
])
def test_allowlist_is_first_middleware_on_websecure(crowdsec, clacks, expected):
    out = _traefik(
        crowdsec_enabled=crowdsec,
        clacks_enabled=clacks,
        traefik_entrypoint_allowlist=["10.0.0.0/8"],
    )
    assert _ep(out, "websecure")["http"]["middlewares"] == expected


def test_allowlist_does_not_touch_web_entrypoint():
    out = _traefik(traefik_entrypoint_allowlist=["10.0.0.0/8"])
    assert "middlewares" not in _ep(out, "web").get("http", {})


def _allowlist_file(**ctx: object) -> str:
    env = Environment(
        loader=FileSystemLoader(ALLOWLIST_TPL.parent), keep_trailing_newline=True, trim_blocks=True
    )
    return env.get_template(ALLOWLIST_TPL.name).render(**ctx)


def test_allowlist_dynamic_file_renders_middleware():
    cfg = yaml.safe_load(
        _allowlist_file(
            traefik_entrypoint_allowlist=["10.0.0.0/8", "192.168.1.0/24"],
            traefik_extra_entrypoints=[],
        )
    )
    assert cfg["http"]["middlewares"] == {
        "entrypoint-allowlist": {"ipAllowList": {"sourceRange": ["10.0.0.0/8", "192.168.1.0/24"]}}
    }


def test_allowlist_dynamic_file_covers_extra_entrypoints_too():
    cfg = yaml.safe_load(
        _allowlist_file(traefik_entrypoint_allowlist=[], traefik_extra_entrypoints=[LAN])
    )
    assert cfg["http"]["middlewares"] == {
        "lan-allowlist": {"ipAllowList": {"sourceRange": LAN["allowlist"]}}
    }


def test_role_deploys_file_only_when_needed():
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
    deploy = next(t for t in tasks if t.get("name") == "Deploy entrypoint allowlist middlewares")
    remove = next(t for t in tasks if t.get("name") == "Remove entrypoint allowlist middlewares when unused")
    assert deploy["ansible.builtin.template"]["src"] == "entrypoint-allowlists.yml.j2"
    assert deploy["ansible.builtin.template"]["dest"].endswith("/entrypoint-allowlists.yml")
    assert remove["ansible.builtin.file"]["state"] == "absent"
    assert remove["ansible.builtin.file"]["path"] == deploy["ansible.builtin.template"]["dest"]
    assert deploy["when"] != remove["when"]


# ---- 5) traefik_extra_entrypoints ----

def test_extra_entrypoint_static_config():
    out = _traefik(traefik_extra_entrypoints=[LAN])
    assert _ep(out, "lan") == {
        "address": ":8443",
        "http": {"maxHeaderBytes": 65536, "middlewares": ["lan-allowlist@file"]},
    }
    # the built-in entrypoints stay as they were
    assert _ep(out, "websecure") == _ep(_traefik(), "websecure")


def test_extra_entrypoint_gets_clacks_but_not_crowdsec():
    out = _traefik(traefik_extra_entrypoints=[LAN], clacks_enabled=True)
    assert _ep(out, "lan")["http"]["middlewares"] == ["lan-allowlist@file", "clacks@file"]


def test_extra_entrypoint_without_allowlist_or_clacks_has_no_middlewares():
    ep = {k: v for k, v in LAN.items() if k != "allowlist"}
    bare = {"address": ":8443", "http": {"maxHeaderBytes": 65536}}
    assert _ep(_traefik(traefik_extra_entrypoints=[ep]), "lan") == bare
    out = _traefik(traefik_extra_entrypoints=[dict(ep, allowlist=[])])
    assert _ep(out, "lan") == bare


def test_extra_entrypoint_port_publish(ansible_jinja_env):
    out = _compose(
        ansible_jinja_env,
        traefik_extra_entrypoints=[dict(LAN, host_port=9443, container_port=8443)],
    )
    assert _ports(out) == ["80:80", "443:443", "10.0.0.5:9443:8443"]


def test_bind_address_and_extra_entrypoint_combine(ansible_jinja_env):
    out = _compose(
        ansible_jinja_env, traefik_bind_address="192.0.2.1", traefik_extra_entrypoints=[LAN]
    )
    assert _ports(out) == ["192.0.2.1:80:80", "192.0.2.1:443:443", "10.0.0.5:8443:8443"]


# ---- 6) validation (fail-closed) ----

@pytest.fixture(scope="module")
def ansible_available() -> None:
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not on PATH")


def _validate(tmp_path: Path, **extra_vars: object):
    wrapper = tmp_path / "wrapper.yml"
    wrapper.write_text(
        textwrap.dedent(
            f"""\
            ---
            - name: wrapper
              hosts: localhost
              connection: local
              gather_facts: false
              tasks:
                - ansible.builtin.import_tasks: {VALIDATE_TASKS}
            """
        )
    )
    vars_file = tmp_path / "vars.json"
    vars_file.write_text(json.dumps(extra_vars))
    return subprocess.run(
        ["ansible-playbook", "-i", "localhost,", str(wrapper), "-e", f"@{vars_file}"],
        capture_output=True,
        text=True,
        check=False,
    )


def test_validate_accepts_defaults_and_full_config(ansible_available, tmp_path):
    assert _validate(tmp_path).returncode == 0
    full = _validate(
        tmp_path,
        traefik_access_log_drop_client_ip=True,
        traefik_access_log_drop_request_path=True,
        traefik_bind_address="10.0.0.5",
        traefik_max_header_bytes=131072,
        traefik_entrypoint_allowlist=["10.0.0.0/8", "fd00::/8", "192.0.2.7"],
        traefik_extra_entrypoints=[LAN, dict(LAN, name="lan-2", container_port=9443, host_port=9443)],
    )
    assert full.returncode == 0, full.stdout + full.stderr


@pytest.mark.parametrize("var,value,needle", [
    ("traefik_access_log_drop_client_ip", "yes", "traefik_access_log_drop_client_ip"),
    ("traefik_access_log_drop_request_path", "yes", "traefik_access_log_drop_request_path"),
    ("traefik_bind_address", "not-an-ip", "traefik_bind_address"),
    ("traefik_bind_address", 5, "traefik_bind_address"),
    ("traefik_entrypoint_allowlist", "10.0.0.0/8", "traefik_entrypoint_allowlist"),
    ("traefik_entrypoint_allowlist", ["10.0.0.0/8", "lan"], "traefik_entrypoint_allowlist"),
    ("traefik_extra_entrypoints", {"name": "lan"}, "traefik_extra_entrypoints"),
    ("traefik_max_header_bytes", "64k", "traefik_max_header_bytes"),
    ("traefik_max_header_bytes", True, "traefik_max_header_bytes"),
    ("traefik_max_header_bytes", 1024, "traefik_max_header_bytes"),
    ("traefik_max_header_bytes", -1, "traefik_max_header_bytes"),
])
def test_validate_rejects_bad_top_level(ansible_available, tmp_path, var, value, needle):
    r = _validate(tmp_path, **{var: value})
    assert r.returncode != 0, r.stdout
    assert needle in r.stdout + r.stderr


@pytest.mark.parametrize("patch", [
    {"name": "LAN"},
    {"name": "lan_1"},
    {"name": ""},
    {"name": "web"},
    {"name": "websecure"},
    {"name": "traefik"},
    {"container_port": 80},
    {"container_port": 443},
    {"container_port": "8443"},
    {"container_port": 70000},
    {"host_port": 0},
    {"host_ip": "lan.example.com"},
    {"allowlist": "10.0.0.0/8"},
    {"allowlist": ["nonsense"]},
])
def test_validate_rejects_bad_extra_entrypoint(ansible_available, tmp_path, patch):
    r = _validate(tmp_path, traefik_extra_entrypoints=[dict(LAN, **patch)])
    assert r.returncode != 0, r.stdout
    assert "traefik_extra_entrypoints" in r.stdout + r.stderr


@pytest.mark.parametrize("missing", ["name", "host_ip", "host_port", "container_port"])
def test_validate_rejects_missing_key(ansible_available, tmp_path, missing):
    ep = {k: v for k, v in LAN.items() if k != missing}
    r = _validate(tmp_path, traefik_extra_entrypoints=[ep])
    assert r.returncode != 0, r.stdout
    assert "traefik_extra_entrypoints" in r.stdout + r.stderr


def test_validate_rejects_duplicates(ansible_available, tmp_path):
    r = _validate(tmp_path, traefik_extra_entrypoints=[LAN, dict(LAN, host_port=9000)])
    assert r.returncode != 0
    assert "duplicate" in r.stdout + r.stderr
    r = _validate(tmp_path, traefik_extra_entrypoints=[LAN, dict(LAN, name="other")])
    assert r.returncode != 0
    assert "duplicate" in r.stdout + r.stderr


def test_defaults_declared_in_role():
    d = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert d["traefik_access_log_drop_client_ip"] is False
    assert d["traefik_access_log_drop_request_path"] is False
    assert d["traefik_bind_address"] == ""
    assert d["traefik_entrypoint_allowlist"] == []
    assert d["traefik_extra_entrypoints"] == []


def test_docs_and_changelog_mention_every_variable():
    docs = (REPO_ROOT / "docs" / "configuration.md").read_text()
    log = (REPO_ROOT / "CHANGELOG.md").read_text().split("## [0.12.2]")[0]
    for var in (
        "traefik_access_log_drop_client_ip",
        "traefik_access_log_drop_request_path",
        "traefik_bind_address",
        "traefik_entrypoint_allowlist",
        "traefik_extra_entrypoints",
        "traefik_max_header_bytes",
    ):
        assert var in docs, var
        assert var in log, var


# ---- 8) traefik_max_header_bytes ----

@pytest.mark.parametrize("ctx,expected", [
    ({}, 65536),
    ({"traefik_max_header_bytes": 131072}, 131072),
    ({"crowdsec_enabled": False}, 65536),
    ({"clacks_enabled": True, "traefik_entrypoint_allowlist": ["10.0.0.0/8"]}, 65536),
])
@pytest.mark.parametrize("allowlist", [[], ["10.0.0.0/8"]])
def test_max_header_bytes_on_every_entrypoint(ctx, expected, allowlist):
    out = _traefik(traefik_extra_entrypoints=[{**LAN, "allowlist": allowlist}], **ctx)
    eps = yaml.safe_load(out)["entryPoints"]
    assert set(eps) == {"web", "websecure", "lan"}
    assert {n: e.get("http", {}).get("maxHeaderBytes") for n, e in eps.items()} == {
        n: expected for n in eps
    }
    assert out.count("\n    http:\n") == len(eps)  # never a duplicate key


def test_max_header_bytes_zero_keeps_traefik_default():
    assert "maxHeaderBytes" not in _traefik(
        traefik_max_header_bytes=0, traefik_extra_entrypoints=[LAN]
    )


def test_max_header_bytes_template_and_role_default_match():
    role = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert role["traefik_max_header_bytes"] == _ep(_traefik(), "websecure")["http"]["maxHeaderBytes"]
