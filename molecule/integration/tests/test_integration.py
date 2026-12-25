"""Integration tests — verify the full Drayve stack after deploy."""

import json


# === Infrastructure ===

def test_docker_running(host):
    """Docker should be running."""
    svc = host.service("docker")
    assert svc.is_running


def test_compose_stack_directory(host):
    """The deploy directory should have docker-compose.yml."""
    f = host.file("/opt/drayve/deploy/stack/docker-compose.yml")
    assert f.exists


def test_env_file_exists(host):
    """.env should exist with restricted permissions."""
    f = host.file("/opt/drayve/deploy/stack/.env")
    assert f.exists
    assert f.mode == 0o600


# === Containers ===

def test_traefik_running(host):
    """Traefik container should be running."""
    cmd = host.run("docker ps --filter name=traefik --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_crowdsec_running(host):
    """CrowdSec container should be running."""
    cmd = host.run("docker ps --filter name=crowdsec --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def _grafana_api(host, path):
    """GET a Grafana API path from inside the container (no published port)."""
    cmd = host.run(f"docker exec grafana curl -fsS -u admin:test-grafana-pw http://localhost:3000{path}")
    assert cmd.rc == 0, cmd.stderr
    return json.loads(cmd.stdout)


def test_grafana_running(host):
    """Grafana should be up without a single restart: a container in a restart
    loop also shows "Up" for a moment."""
    state = json.loads(host.check_output("docker inspect grafana"))[0]
    assert state["State"]["Status"] == "running"
    assert state["RestartCount"] == 0


def test_grafana_health(host):
    """Grafana should answer /api/health with 200."""
    code = host.check_output(
        "docker exec grafana curl -sS -o /dev/null -w '%{http_code}' http://localhost:3000/api/health"
    )
    assert code == "200"


def test_grafana_root_receiver_without_smtp_is_slack_default(host):
    """Slack without SMTP: the running Grafana routes to slack-default, critical to slack-critical."""
    policy = _grafana_api(host, "/api/v1/provisioning/policies")
    assert policy["receiver"] == "slack-default"
    assert [r["receiver"] for r in policy["routes"]] == ["slack-critical"]
    names = {cp["name"] for cp in _grafana_api(host, "/api/v1/provisioning/contact-points")}
    assert {"slack-default", "slack-critical"} <= names


def test_prometheus_running(host):
    """Prometheus container should be running (full profile)."""
    cmd = host.run("docker ps --filter name=prometheus --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_loki_running(host):
    """Loki container should be running (full profile)."""
    cmd = host.run("docker ps --filter name=loki --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_alloy_running(host):
    """Alloy container should be running."""
    cmd = host.run("docker ps --filter name=alloy --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_node_exporter_running(host):
    """Node exporter container should be running."""
    cmd = host.run("docker ps --filter name=node-exporter --format '{{.Status}}'")
    assert "Up" in cmd.stdout


# === Ports ===

def test_port_80_listening(host):
    """Port 80 should be listening (Traefik HTTP)."""
    assert host.socket("tcp://0.0.0.0:80").is_listening


def test_port_443_listening(host):
    """Port 443 should be listening (Traefik HTTPS)."""
    assert host.socket("tcp://0.0.0.0:443").is_listening


# === Config files ===

def test_traefik_config(host):
    """Traefik config should exist."""
    f = host.file("/opt/drayve/deploy/stack/traefik/config/traefik.yml")
    assert f.exists


def test_acme_json_permissions(host):
    """acme.json should have 600 permissions."""
    f = host.file("/opt/drayve/deploy/stack/traefik/certs/acme.json")
    assert f.exists
    assert f.mode == 0o600


def test_prometheus_config(host):
    """Prometheus config should exist."""
    f = host.file("/opt/drayve/deploy/stack/monitoring/prometheus/prometheus.yml")
    assert f.exists


def test_alloy_config(host):
    """Alloy config should exist."""
    f = host.file("/opt/drayve/deploy/stack/monitoring/alloy/config.alloy")
    assert f.exists


def test_landing_page(host):
    """Landing page should be deployed."""
    f = host.file("/opt/drayve/deploy/stack/landing/index.html")
    assert f.exists
    assert f.contains("test.drayve.local")


# === Firewall ===

def test_ufw_active(host):
    """UFW should be active."""
    cmd = host.run("ufw status")
    assert "Status: active" in cmd.stdout


# === Grafana dashboards ===

def test_grafana_dashboards_provisioned(host):
    """Grafana dashboard JSONs should be provisioned."""
    d = host.file("/opt/drayve/deploy/stack/monitoring/grafana/provisioning/dashboards/json")
    assert d.exists
    assert d.is_directory
    cmd = host.run("ls /opt/drayve/deploy/stack/monitoring/grafana/provisioning/dashboards/json/*.json")
    assert cmd.rc == 0
