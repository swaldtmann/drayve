"""Test: basic auth + full monitoring — no LLDAP."""

import json
import time


# === Auth: basic ===

def test_no_lldap_container(host):
    """LLDAP should NOT be running."""
    cmd = host.run("docker ps --filter name=lldap --format '{{.Names}}'")
    assert cmd.stdout.strip() == ""


def test_basic_auth_middleware(host):
    """Traefik should have basic auth middleware configured."""
    f = host.file("/opt/drayve/deploy/stack/traefik/config/dynamic/auth-basic.yml")
    assert f.exists
    assert f.contains("basicAuth")


# === Monitoring: full ===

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


def test_grafana_root_receiver_with_smtp_and_slack(host):
    """SMTP + Slack: root is the mail contact point, critical goes to slack-critical."""
    policy = _grafana_api(host, "/api/v1/provisioning/policies")
    assert policy["receiver"] == "grafana-smtp-email"
    assert [r["receiver"] for r in policy["routes"]] == ["slack-critical"]
    names = {cp["name"] for cp in _grafana_api(host, "/api/v1/provisioning/contact-points")}
    assert {"grafana-smtp-email", "slack-critical"} <= names
    assert "slack-default" not in names


def test_prometheus_running(host):
    """Prometheus should be running."""
    cmd = host.run("docker ps --filter name=prometheus --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_loki_running(host):
    """Loki should be running."""
    cmd = host.run("docker ps --filter name=loki --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_node_exporter_running(host):
    """Node exporter should be running."""
    cmd = host.run("docker ps --filter name=node-exporter --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_cadvisor_running(host):
    """cAdvisor should be running."""
    cmd = host.run("docker ps --filter name=cadvisor --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_alloy_running(host):
    """Alloy should be running."""
    cmd = host.run("docker ps --filter name=alloy --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def _loki_label_values(host, label):
    """Values of a Loki label. The loki image has no shell/wget/curl and no host
    port, so ask the container's bridge IP from the VM host."""
    ip = host.run(
        "docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' loki"
    ).stdout.split()
    if not ip:
        return []
    cmd = host.run(f"curl -fsS http://{ip[0]}:3100/loki/api/v1/label/{label}/values")
    if cmd.rc != 0:
        return []
    try:
        return json.loads(cmd.stdout).get("data") or []
    except ValueError:
        return []


def _wait_for_label_value(host, label, value, timeout=90):
    """Logs take a few seconds to arrive; poll the Loki API until value shows up."""
    deadline = time.time() + timeout
    values = []
    while time.time() < deadline:
        values = _loki_label_values(host, label)
        if value in values:
            return values
        time.sleep(5)
    return values


def test_alloy_ships_container_logs_with_container_label(host):
    """Container logs reach Loki with the label `container` (unchanged label name)."""
    values = _wait_for_label_value(host, "container", "traefik")
    assert "traefik" in values, f"label container values: {values}"


def test_alloy_ships_container_logs_with_service_label(host):
    """Container logs reach Loki with the label `service` (unchanged label name)."""
    values = _wait_for_label_value(host, "service", "traefik")
    assert "traefik" in values, f"label service values: {values}"


# === Infrastructure ===

def test_docker_running(host):
    """Docker should be running."""
    svc = host.service("docker")
    assert svc.is_running


def test_compose_file(host):
    """docker-compose.yml should exist."""
    f = host.file("/opt/drayve/deploy/stack/docker-compose.yml")
    assert f.exists


def test_landing_page(host):
    """Landing page should be deployed."""
    f = host.file("/opt/drayve/deploy/stack/landing/index.html")
    assert f.exists


def test_traefik_running(host):
    """Traefik should be running."""
    cmd = host.run("docker ps --filter name=traefik --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_traefik_access_log_logrotate_rule(host):
    """Access log retention: daily, rotate 13 + maxage 14, USR1 to traefik."""
    f = host.file("/etc/logrotate.d/drayve-traefik")
    assert f.exists
    assert f.contains("rotate 13")
    assert f.contains("maxage 14")
    assert f.contains("kill -USR1 1")
    assert not f.contains("docker kill")
    assert host.run("logrotate -d /etc/logrotate.d/drayve-traefik").rc == 0
