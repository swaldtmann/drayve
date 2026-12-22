"""examples/log-agent: log shipper for hosts that are not drayve hosts (kakapo, prod-hub,
ewh-odoo-dev, komodo ...) with the same sender behaviour as the drayve monitoring role:
login from a password FILE (never inline), write-ahead log, host label.

Run: ``pytest tests/python/test_log_agent_example.py``
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

DIR = Path(__file__).resolve().parents[2] / "examples" / "log-agent"


def _compose():
    return yaml.safe_load((DIR / "docker-compose.yml").read_text())


def test_files_exist():
    for name in ("docker-compose.yml", "config.alloy", "agent.env.example", "README.md"):
        assert (DIR / name).is_file(), name


def test_compose_runs_alloy_with_experimental_level_for_the_wal():
    svc = _compose()["services"]["alloy"]
    assert svc["image"].startswith("grafana/alloy:v")
    assert "--stability.level=experimental" in svc["command"]
    assert any(v.startswith("alloy_data:") for v in svc["volumes"])
    assert "alloy_data" in _compose()["volumes"]


def test_compose_mounts_password_as_file_and_reads_settings_from_env_file():
    svc = _compose()["services"]["alloy"]
    assert any("secrets/loki-password:/etc/alloy/loki-password:ro" in v for v in svc["volumes"])
    assert svc["env_file"] == ["agent.env"]


def test_compose_mounts_logs_read_only_and_limits_memory():
    svc = _compose()["services"]["alloy"]
    assert "/var/log:/var/log:ro" in svc["volumes"]
    assert all(":ro" in v for v in svc["volumes"] if v.startswith("/var/") or v.startswith("/run/") or v.startswith("/etc/"))
    assert svc["mem_limit"]


def test_config_has_wal_basic_auth_from_file_and_host_label_from_env():
    cfg = (DIR / "config.alloy").read_text()
    assert re.search(r"wal \{\s*enabled\s*=\s*true", cfg)
    assert 'password_file = "/etc/alloy/loki-password"' in cfg
    assert 'sys.env("LOKI_URL")' in cfg
    assert 'sys.env("LOKI_USER")' in cfg
    assert 'sys.env("HOST_LABEL")' in cfg
    assert 'loki.source.journal' in cfg and 'loki.source.docker' in cfg


def test_config_endpoint_retries_forever_with_capped_backoff():
    cfg = (DIR / "config.alloy").read_text()
    endpoint = cfg.split("endpoint {", 1)[1].split("\n  }\n", 1)[0]
    assert "max_backoff_retries = 0" in endpoint
    assert 'max_backoff_period  = "30s"' in endpoint


def test_no_plaintext_password_anywhere():
    for p in DIR.iterdir():
        text = p.read_text()
        assert not re.search(r"^\s*password\s*=", text, re.M), p.name
        assert not re.search(r"\$2[aby]\$|\$apr1\$", text), p.name


def test_env_example_names_every_variable_the_config_reads():
    cfg = (DIR / "config.alloy").read_text()
    env = (DIR / "agent.env.example").read_text()
    for var in set(re.findall(r'sys\.env\("([A-Z_]+)"\)', cfg)):
        assert re.search(rf"^{var}=", env, re.M), var


def test_compose_alloy_uses_socket_proxy_not_docker_socket():
    c = _compose()
    alloy, proxy = c["services"]["alloy"], c["services"]["docker-socket-proxy"]
    assert not any("docker.sock" in v for v in alloy["volumes"])
    env = {str(k): str(v) for k, v in proxy["environment"].items()}
    assert env["POST"] == "0" and env["CONTAINERS"] == "1"
    assert "ports" not in proxy
    assert proxy["volumes"] == ["/var/run/docker.sock:/var/run/docker.sock:ro"]
    assert not proxy["image"].endswith(":latest")
    assert proxy["networks"] == ["docker-api"]
    assert c["networks"]["docker-api"]["internal"] is True
    cfg = (DIR / "config.alloy").read_text()
    assert "unix:///var/run/docker.sock" not in cfg
    assert cfg.count("tcp://docker-socket-proxy:2375") == 2
