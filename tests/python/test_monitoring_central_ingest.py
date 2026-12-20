"""A monitoring centre (a host with Loki) can take logs from other hosts, and a
sender can buffer on disk while the link is down.

Covers:

1. Alloy write-ahead log (``monitoring_loki_wal_max_age``): off by default (config
   byte-identical to before), a ``wal`` block with ``max_segment_age`` when set.
2. Loki ingest on the centre (``monitoring_loki_ingest_enabled``):
   - Traefik routers on the Loki service: ONE router for ``POST /loki/api/v1/push``
     behind basic auth, ONE catch-all on the same host that answers 403 for every
     other path/method (Loki's read API must never be reachable from outside).
   - dynamic Traefik file with the login (users from secrets), a body-size limit,
     a rate limit and the deny middleware.
   - tasks: the file is only written with a host and at least one user, and it is
     removed again when ingest is switched off.

Run: ``pytest tests/python/test_monitoring_central_ingest.py``
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE = REPO_ROOT / "ansible" / "roles" / "monitoring"
COMPOSE_TEMPLATE = REPO_ROOT / "ansible" / "templates" / "docker-compose.yml.j2"
SCHEMA = REPO_ROOT / "config" / "stack.schema.yaml"

_JINJA_IF_TAG = re.compile(r"{%-?\s*if\b|{%-?\s*endif\s*-?%}")


@pytest.fixture
def env(ansible_jinja_env):
    e = ansible_jinja_env(ROLE / "templates", strict=True)
    e.trim_blocks = True
    return e


@pytest.fixture
def compose_env(ansible_jinja_env):
    e = ansible_jinja_env(ROLE / "templates", strict=False)
    e.trim_blocks = True
    return e


# ---- 1) WAL on the sender ---------------------------------------------------


def _alloy(env, **overrides):
    ctx = {
        "_alloy_loki_url": "https://loki-in.example.org/loki/api/v1/push",
        "_alloy_loki_basic_auth_user": "",
        "_alloy_host_label": "",
        "_alloy_loki_wal_max_age": "",
        "monitoring_extra_log_files": [],
    }
    ctx.update(overrides)
    return env.get_template("alloy-config.alloy.j2").render(**ctx)


def test_alloy_without_wal_age_has_no_wal_block(env):
    assert "wal" not in _alloy(env, _alloy_loki_wal_max_age="")


def test_alloy_with_wal_age_renders_enabled_wal_block(env):
    rendered = _alloy(env, _alloy_loki_wal_max_age="48h")
    assert re.search(r"wal \{\s*enabled\s*=\s*true\s*max_segment_age\s*=\s*\"48h\"\s*\}", rendered), rendered


def test_alloy_wal_block_sits_inside_loki_write(env):
    rendered = _alloy(env, _alloy_loki_wal_max_age="48h", _alloy_host_label="genua")
    write = rendered[rendered.index('loki.write "default"') :]
    assert write.index("wal {") < write.index("external_labels")
    assert write.rstrip().endswith("}")


def test_wal_default_is_off_and_resolved_from_stack_or_flat_var():
    assert yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())["monitoring_loki_wal_max_age"] == ""
    tasks = (ROLE / "tasks" / "main.yml").read_text()
    assert "monitoring.loki_wal_max_age | default(monitoring_loki_wal_max_age)" in tasks


# ---- 2) ingest labels on the Loki service -----------------------------------


def _loki_snippet() -> str:
    text = COMPOSE_TEMPLATE.read_text()
    start = text.index("{% if monitoring_services.loki")
    depth, pos = 0, start
    for m in _JINJA_IF_TAG.finditer(text, start):
        depth += -1 if "endif" in m.group() else 1
        if depth == 0:
            pos = m.end()
            break
    return text[start : text.index("\n", pos) + 1]


def _loki_service(env, **ctx):
    base = {
        "monitoring_services": {"loki": True},
        "loki_image": "grafana/loki:3.7.9",
        "mem_loki": "1g",
        "traefik_certresolver": "letsencrypt",
        "monitoring_loki_ingest_enabled": False,
        "monitoring_loki_ingest_host": "",
        "monitoring_loki_ingest_entrypoint": "websecure",
    }
    base.update(ctx)
    text = "services:\n" + env.from_string(_loki_snippet()).render(**base)
    return yaml.safe_load(text)["services"]["loki"]


def _labels(svc) -> dict:
    out = {}
    for item in svc.get("labels", []):
        k, v = item.split("=", 1)
        out[k] = v
    return out


INGEST = {
    "monitoring_loki_ingest_enabled": True,
    "monitoring_loki_ingest_host": "loki-in.example.org",
}


def test_loki_without_ingest_has_no_labels(compose_env):
    assert "labels" not in _loki_service(compose_env)


def test_loki_ingest_disabled_even_with_host_has_no_labels(compose_env):
    svc = _loki_service(compose_env, monitoring_loki_ingest_host="loki-in.example.org")
    assert "labels" not in svc


def test_loki_ingest_push_router_is_post_only_on_the_push_path(compose_env):
    lab = _labels(_loki_service(compose_env, **INGEST))
    rule = lab["traefik.http.routers.loki-ingest.rule"]
    assert rule == "Host(`loki-in.example.org`) && Path(`/loki/api/v1/push`) && Method(`POST`)"
    assert lab["traefik.http.routers.loki-ingest.tls"] == "true"
    assert lab["traefik.http.routers.loki-ingest.tls.certresolver"] == "letsencrypt"
    assert lab["traefik.http.routers.loki-ingest.entrypoints"] == "websecure"


def test_loki_ingest_push_router_requires_login_and_limits(compose_env):
    lab = _labels(_loki_service(compose_env, **INGEST))
    mids = lab["traefik.http.routers.loki-ingest.middlewares"].split(",")
    # rate limit BEFORE the login (else password guessing is not throttled), body limit AFTER it
    # (else an unauthenticated caller makes Traefik buffer a large body)
    assert mids == ["loki-ingest-rate@file", "loki-ingest-auth@file", "loki-ingest-limit@file"]


def test_loki_ingest_catch_all_denies_everything_else_on_the_host(compose_env):
    lab = _labels(_loki_service(compose_env, **INGEST))
    assert lab["traefik.http.routers.loki-ingest-deny.rule"] == "Host(`loki-in.example.org`)"
    assert lab["traefik.http.routers.loki-ingest-deny.middlewares"] == "loki-ingest-deny@file"
    assert lab["traefik.http.routers.loki-ingest-deny.tls"] == "true"
    # lower priority than the push router, so only what is not the push path lands here
    assert int(lab["traefik.http.routers.loki-ingest-deny.priority"]) < int(
        lab["traefik.http.routers.loki-ingest.priority"]
    )


def test_loki_ingest_both_routers_use_the_configured_entrypoint(compose_env):
    lab = _labels(_loki_service(compose_env, monitoring_loki_ingest_entrypoint="ingest", **INGEST))
    assert lab["traefik.http.routers.loki-ingest.entrypoints"] == "ingest"
    assert lab["traefik.http.routers.loki-ingest-deny.entrypoints"] == "ingest"


def test_loki_ingest_service_points_at_loki_port(compose_env):
    lab = _labels(_loki_service(compose_env, **INGEST))
    assert lab["traefik.http.services.loki-ingest.loadbalancer.server.port"] == "3100"
    assert lab["traefik.http.routers.loki-ingest.service"] == "loki-ingest"
    assert lab["traefik.http.routers.loki-ingest-deny.service"] == "loki-ingest"


def test_loki_still_publishes_no_host_port(compose_env):
    assert "ports" not in _loki_service(compose_env, **INGEST)


# ---- 3) dynamic Traefik file ------------------------------------------------


def _dynamic(env, **overrides):
    ctx = {
        "monitoring_loki_ingest_users": ["genua:$2y$05$abcdefghijklmnopqrstuv", "buckbeak:$apr1$x$y"],
        "monitoring_loki_ingest_allowlist": [],
        "monitoring_loki_ingest_max_body_bytes": 10485760,
        "monitoring_loki_ingest_rate_average": 20,
        "monitoring_loki_ingest_rate_burst": 60,
    }
    ctx.update(overrides)
    return yaml.safe_load(env.get_template("loki-ingest.yml.j2").render(**ctx))["http"]["middlewares"]


def test_dynamic_file_carries_users_and_strips_the_auth_header(env):
    auth = _dynamic(env)["loki-ingest-auth"]["basicAuth"]
    assert auth["users"] == ["genua:$2y$05$abcdefghijklmnopqrstuv", "buckbeak:$apr1$x$y"]
    assert auth["removeHeader"] is True
    assert auth["realm"] == "loki-ingest"


def test_dynamic_file_limits_body_and_rate(env):
    mids = _dynamic(env)
    assert mids["loki-ingest-limit"]["buffering"]["maxRequestBodyBytes"] == 10485760
    assert mids["loki-ingest-rate"]["rateLimit"] == {"average": 20, "burst": 60, "period": "1s"}


def test_dynamic_file_deny_middleware_allows_only_a_never_used_source(env):
    assert _dynamic(env)["loki-ingest-deny"]["ipAllowList"]["sourceRange"] == ["192.0.2.0/32"]


def test_dynamic_file_without_allowlist_has_no_source_restriction(env):
    assert "loki-ingest-allow" not in _dynamic(env)


def test_dynamic_file_allowlist_adds_a_middleware(env):
    mids = _dynamic(env, monitoring_loki_ingest_allowlist=["178.104.236.69/32"])
    assert mids["loki-ingest-allow"]["ipAllowList"]["sourceRange"] == ["178.104.236.69/32"]


def test_push_router_puts_allowlist_first_when_set(compose_env):
    lab = _labels(_loki_service(compose_env, monitoring_loki_ingest_allowlist=["1.2.3.4/32"], **INGEST))
    mids = lab["traefik.http.routers.loki-ingest.middlewares"].split(",")
    assert mids[0] == "loki-ingest-allow@file"
    assert mids.index("loki-ingest-rate@file") < mids.index("loki-ingest-auth@file") < mids.index("loki-ingest-limit@file")


def test_hash_with_dollar_signs_survives_templating(env):
    users = ["a:$2y$10$Zk0/." + "x" * 40]
    assert _dynamic(env, monitoring_loki_ingest_users=users)["loki-ingest-auth"]["basicAuth"]["users"] == users


# ---- 4) tasks ----------------------------------------------------------------


def _tasks():
    return yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())


def _by_name(fragment):
    hits = [t for t in _tasks() if fragment in t.get("name", "")]
    assert len(hits) == 1, f"expected exactly one task matching {fragment!r}, got {len(hits)}"
    return hits[0]


def test_defaults_ingest_is_off_and_bounded():
    d = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert d["monitoring_loki_ingest_enabled"] is False
    assert d["monitoring_loki_ingest_host"] == ""
    assert d["monitoring_loki_ingest_entrypoint"] == "websecure"
    assert d["monitoring_loki_ingest_users"] == []
    assert d["monitoring_loki_ingest_allowlist"] == []
    assert d["monitoring_loki_ingest_max_body_bytes"] <= 16 * 1024 * 1024


def test_assert_needs_host_users_and_a_local_loki():
    task = _by_name("Assert Loki ingest")
    text = str(task["ansible.builtin.assert"]["that"])
    assert "monitoring_loki_ingest_host" in text
    assert "monitoring_loki_ingest_users" in text
    assert "_mon_loki" in text
    assert "monitoring_loki_ingest_enabled" in str(task["when"])


def test_assert_rejects_users_without_a_password_hash():
    task = _by_name("Assert Loki ingest")
    text = str(task["ansible.builtin.assert"]["that"])
    assert "reject(" in text


def test_dynamic_file_task_writes_into_traefik_dynamic_dir_with_no_log():
    task = _by_name("Deploy Loki ingest Traefik middlewares")
    assert task["ansible.builtin.template"]["src"] == "loki-ingest.yml.j2"
    assert task["ansible.builtin.template"]["dest"].endswith("/loki-ingest.yml")
    assert "traefik_dynamic_dir" in task["ansible.builtin.template"]["dest"]
    assert task["ansible.builtin.template"]["mode"] == "0600"
    assert task["no_log"] is True


def test_dynamic_file_removed_when_ingest_is_off():
    task = _by_name("Remove Loki ingest Traefik middlewares")
    assert task["ansible.builtin.file"]["state"] == "absent"
    assert "not" in str(task["when"]) and "monitoring_loki_ingest_enabled" in str(task["when"])


def test_ingest_tasks_run_under_monitoring_and_secrets_scope_guard():
    for frag in ("Assert Loki ingest", "Deploy Loki ingest Traefik middlewares"):
        assert "monitoring" in _by_name(frag)["tags"]


def test_ingest_users_come_from_secrets():
    secrets = (REPO_ROOT / "ansible" / "roles" / "secrets" / "tasks" / "main.yml").read_text()
    assert "monitoring_loki_ingest_users: \"{{ host_secrets.monitoring_loki_ingest_users | default([]) }}\"" in secrets


def test_ingest_user_password_hash_never_in_a_plain_default():
    d = (ROLE / "defaults" / "main.yml").read_text()
    assert not re.search(r"\$2[aby]\$|\$apr1\$", d)


# ---- 5) schema / docs ---------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "monitoring_loki_wal_max_age",
        "monitoring_loki_ingest_enabled",
        "monitoring_loki_ingest_host",
        "monitoring_loki_ingest_entrypoint",
        "monitoring_loki_ingest_allowlist",
    ],
)
def test_schema_documents_key(key):
    assert key in yaml.safe_load(SCHEMA.read_text())["properties"]


def test_docs_mention_ingest_and_wal():
    doc = (REPO_ROOT / "docs" / "configuration.md").read_text()
    assert "monitoring_loki_ingest_enabled" in doc
    assert "monitoring_loki_wal_max_age" in doc


# ---- 6) Alloy needs the experimental stability level for the WAL ------------
# Found by running Alloy v1.21.3 for real: `alloy validate` accepts a wal block, but
# `alloy run` refuses it with "enabling wal requires stability.level flag to be
# experimental". Without the flag the container would crash-loop and ship nothing.


def _alloy_command(env, **ctx):
    text = COMPOSE_TEMPLATE.read_text()
    start = text.index("{% if monitoring_services.alloy")
    depth, pos = 0, start
    for m in _JINJA_IF_TAG.finditer(text, start):
        depth += -1 if "endif" in m.group() else 1
        if depth == 0:
            pos = m.end()
            break
    snippet = text[start : text.index("\n", pos) + 1]
    base = {"monitoring_services": {"alloy": True}, "alloy_image": "x", "mem_alloy": "1m"}
    base.update(ctx)
    return yaml.safe_load("services:\n" + env.from_string(snippet).render(**base))["services"]["alloy"]["command"]


def test_alloy_command_has_no_stability_flag_without_wal(compose_env):
    assert "stability.level" not in _alloy_command(compose_env, _deploy_alloy_wal_max_age="")


def test_alloy_command_has_no_stability_flag_when_wal_undefined(compose_env):
    assert "stability.level" not in _alloy_command(compose_env)


def test_alloy_command_enables_experimental_level_with_wal(compose_env):
    cmd = _alloy_command(compose_env, _deploy_alloy_wal_max_age="48h")
    assert "--stability.level=experimental" in cmd
    assert cmd.index("--stability.level=experimental") < cmd.index("/etc/alloy/config.alloy")


def test_deploy_role_resolves_wal_age_for_the_compose_template():
    text = (REPO_ROOT / "ansible" / "roles" / "deploy" / "tasks" / "main.yml").read_text()
    assert "_deploy_alloy_wal_max_age: \"{{ monitoring.loki_wal_max_age | default(monitoring_loki_wal_max_age) | default('') }}\"" in text


# ---- 7) several entrypoints for the ingest + extra_hosts for the sender ------


def test_ingest_entrypoint_may_list_several_entrypoints(compose_env):
    lab = _labels(_loki_service(compose_env, monitoring_loki_ingest_entrypoint="ingest,ingest-dmz", **INGEST))
    assert lab["traefik.http.routers.loki-ingest.entrypoints"] == "ingest,ingest-dmz"


def test_assert_accepts_comma_list_but_not_garbage_entrypoints():
    task = _by_name("Assert Loki ingest")
    text = "\n".join(task["ansible.builtin.assert"]["that"])
    m = re.search(r"monitoring_loki_ingest_entrypoint \| regex_search\('([^']+)'\)", text)
    assert m, text
    rx = re.compile(m.group(1))
    for ok in ("websecure", "ingest", "ingest,ingest-dmz"):
        assert rx.search(ok), ok
    for bad in ("", "a b", "a,", ",a", "A", "a;b", "a`) || Host(`x"):
        assert not rx.search(bad), bad


def _alloy_service(env, **ctx):
    text = COMPOSE_TEMPLATE.read_text()
    start = text.index("{% if monitoring_services.alloy")
    depth, pos = 0, start
    for m in _JINJA_IF_TAG.finditer(text, start):
        depth += -1 if "endif" in m.group() else 1
        if depth == 0:
            pos = m.end()
            break
    snippet = text[start : text.index("\n", pos) + 1]
    base = {"monitoring_services": {"alloy": True}, "alloy_image": "x", "mem_alloy": "1m"}
    base.update(ctx)
    return yaml.safe_load("services:\n" + env.from_string(snippet).render(**base))["services"]["alloy"]


def test_alloy_without_extra_hosts_has_no_extra_hosts_key(compose_env):
    assert "extra_hosts" not in _alloy_service(compose_env)
    assert "extra_hosts" not in _alloy_service(compose_env, monitoring_alloy_extra_hosts=[])


def test_alloy_extra_hosts_are_rendered(compose_env):
    svc = _alloy_service(compose_env, monitoring_alloy_extra_hosts=["loki-in.gorilla.example.org:10.0.2.32"])
    assert svc["extra_hosts"] == ["loki-in.gorilla.example.org:10.0.2.32"]


def test_extra_hosts_default_empty_and_validated():
    d = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert d["monitoring_alloy_extra_hosts"] == []
    task = _by_name("Assert Alloy extra_hosts")
    assert "monitoring_alloy_extra_hosts" in str(task["ansible.builtin.assert"]["that"])
    assert "monitoring_alloy_extra_hosts" in yaml.safe_load(SCHEMA.read_text())["properties"]


def test_assert_accepts_bcrypt_only_not_apr1():
    task = _by_name("Assert Loki ingest")
    cond = next(c for c in task["ansible.builtin.assert"]["that"] if "reject('regex'" in c)
    pattern = re.search(r"reject\('regex', '([^']+)'\)", cond).group(1)
    rx = re.compile(pattern)
    for ok in ("a:$2y$10$" + "x" * 30, "a:$2b$12$" + "x" * 30, "a:$2a$10$" + "x" * 30):
        assert rx.match(ok), ok
    for bad in ("a:$apr1$salt$hashhash", "a:{SHA}abc", "a:plain", "a:$1$salt$md5crypt"):
        assert not rx.match(bad), bad


def test_ingest_deny_source_is_not_loopback():
    text = (ROLE / "templates" / "loki-ingest.yml.j2").read_text()
    deny = text.split("loki-ingest-deny:")[1].split("loki-ingest-allow:")[0]
    assert "127.0.0.1" not in deny
    assert "192.0.2.0/32" in deny
