"""Test: monitoring centre — Loki ingest behind Traefik (login, push path only)
and an Alloy sender with a WAL whose target is down first.

Real requests: curl on the test VM against Traefik on 127.0.0.1:443 with
`--resolve <ingest-host>:443:127.0.0.1 -k` (default Traefik certificate; ACME
cannot work in a test VM). Loki is queried through its bridge IP, never through
the ingest host.
"""

import json
import shlex
import time

INGEST_HOST = "loki-ingest.test.drayve.local"
PUSH_PATH = "/loki/api/v1/push"
USER = "molecule-ingest"
# Throw-away password; the bcrypt hash of it is monitoring_loki_ingest_users in molecule.yml.
PASSWORD = "wegwerf-Pass-7Xk2"


def _curl(host, path, method="GET", auth=None, body=None, extra=None):
    """-> (http status, response body). Status 000 = no HTTP answer at all."""
    args = [
        "curl", "-sk", "-o", "/tmp/molecule-curl-body", "-w", "%{http_code}",
        "--resolve", f"{INGEST_HOST}:443:127.0.0.1",
        "--path-as-is", "-X", method,
    ]
    if auth:
        args += ["-u", f"{auth[0]}:{auth[1]}"]
    if body is not None:
        args += ["-H", "Content-Type: application/json", "--data-binary", body]
    args += (extra or [])
    args.append(f"https://{INGEST_HOST}{path}")
    cmd = host.run(" ".join(shlex.quote(a) for a in args))
    status = int(cmd.stdout.strip() or 0)
    payload = host.run("cat /tmp/molecule-curl-body").stdout
    return status, payload


def _push_body(job, line):
    return json.dumps({
        "streams": [{
            "stream": {"job": job},
            "values": [[str(time.time_ns()), line]],
        }]
    })


def _container_ip(host, name):
    ips = host.run(
        f"docker inspect -f '{{{{range .NetworkSettings.Networks}}}}{{{{.IPAddress}}}} {{{{end}}}}' {name}"
    ).stdout.split()
    return ips[0] if ips else ""


def _loki_query(host, ip, logql):
    """Lines of a LogQL query (last hour) against a Loki reached by its bridge IP."""
    cmd = host.run(
        "curl -fsS -G http://%s:3100/loki/api/v1/query_range "
        "--data-urlencode %s --data-urlencode 'since=1h' --data-urlencode 'limit=1000'"
        % (ip, shlex.quote("query=" + logql))
    )
    if cmd.rc != 0:
        return []
    try:
        result = json.loads(cmd.stdout)["data"]["result"]
    except (ValueError, KeyError):
        return []
    return [(int(ts), line) for s in result for ts, line in s["values"]]


def _wait(fn, timeout, interval=3):
    deadline = time.time() + timeout
    value = fn()
    while not value and time.time() < deadline:
        time.sleep(interval)
        value = fn()
    return value


def _wait_loki_ready(host, name, timeout=120):
    def ready():
        ip = _container_ip(host, name)
        return ip and host.run(f"curl -fsS http://{ip}:3100/ready").rc == 0
    return _wait(ready, timeout)


# === Centre: Loki ingest ===

def test_loki_and_traefik_running(host):
    for name in ("loki", "traefik", "alloy"):
        out = host.run(f"docker ps --filter name=^{name}$ --format '{{{{.Status}}}}'").stdout
        assert "Up" in out, name
    assert _wait_loki_ready(host, "loki"), "loki not ready"


def test_loki_retention_from_variable(host):
    cfg = host.file("/opt/drayve/deploy/stack/monitoring/loki/loki-config.yml")
    assert cfg.contains('retention_period: "336h"')


def test_loki_has_no_host_port(host):
    """No host port for Loki: 127.0.0.1:3100 on the VM is not served."""
    assert host.run("docker port loki").stdout.strip() == ""
    assert host.run("curl -s -m 5 -o /dev/null http://127.0.0.1:3100/ready").rc != 0


def test_push_without_login_is_401(host):
    status, _ = _curl(host, PUSH_PATH, "POST", body=_push_body("molecule-ingest", "no login"))
    assert status == 401


def test_push_with_wrong_password_is_401(host):
    status, _ = _curl(host, PUSH_PATH, "POST", auth=(USER, PASSWORD + "x"),
                      body=_push_body("molecule-ingest", "wrong password"))
    assert status == 401


def test_push_with_wrong_user_is_401(host):
    status, _ = _curl(host, PUSH_PATH, "POST", auth=("nobody", PASSWORD),
                      body=_push_body("molecule-ingest", "wrong user"))
    assert status == 401


def test_push_with_login_is_204_and_line_arrives_in_loki(host):
    assert _wait_loki_ready(host, "loki")
    marker = f"molecule-ingest-line-{time.time_ns()}"
    status, _ = _curl(host, PUSH_PATH, "POST", auth=(USER, PASSWORD),
                      body=_push_body("molecule-ingest", marker))
    assert status == 204
    # Query directly in the Docker network, not through the ingest host.
    ip = _container_ip(host, "loki")
    lines = _wait(lambda: [l for _, l in _loki_query(host, ip, '{job="molecule-ingest"}') if l == marker], 60)
    assert lines == [marker]


def test_get_on_push_path_is_no_success(host):
    for auth in (None, (USER, PASSWORD)):
        status, _ = _curl(host, PUSH_PATH, "GET", auth=auth)
        assert status in (403, 404, 405), (auth, status)


def test_read_paths_on_ingest_host_are_403(host):
    for path in ("/loki/api/v1/query?query=%7Bjob%3D%22molecule-ingest%22%7D",
                 "/loki/api/v1/query_range?query=%7Bjob%3D%22molecule-ingest%22%7D",
                 "/loki/api/v1/labels",
                 "/ready",
                 "/metrics"):
        # with and without a valid login: the login must not open anything but push
        for auth in (None, (USER, PASSWORD)):
            status, _ = _curl(host, path, "GET", auth=auth)
            assert status == 403, (path, auth, status)


def test_other_methods_on_push_path_are_no_success(host):
    for method in ("PUT", "DELETE", "PATCH"):
        status, _ = _curl(host, PUSH_PATH, method, auth=(USER, PASSWORD), body="{}")
        assert not (200 <= status < 300), (method, status)


# Traefik v3 sanitizes paths before routing (merges "//", decodes unreserved %-escapes such as %70 = "p"),
# so these reach the push router as the push path itself: allowed with a login (same function), never
# without one (runs #233/#234).
NORMALIZED_PUSH_VARIANTS = ("//loki/api/v1/push", "/loki/api/v1/%70ush")
# Everything else is a different path: no 2xx with or without a login, nothing reaches Loki.
FOREIGN_PUSH_VARIANTS = ("/loki/api/v1/push/", "/loki/api/v1/push/../labels",
                         "/LOKI/api/v1/push", "/loki/api/v1/push;x=1")


def test_normalized_push_variants_still_need_the_login(host):
    """A path Traefik normalizes to the push path keeps the login: no login, no push."""
    bad = []
    for path in NORMALIZED_PUSH_VARIANTS:
        status, _ = _curl(host, path, "POST", body=_push_body("molecule-ingest", "variant-noauth " + path))
        if status != 401:
            bad.append((path, status))
    assert not bad, bad


def test_push_path_variants_are_no_success(host):
    """Pushes through foreign path variants must not reach Loki (no 2xx at all). Collects every hit."""
    bad = []
    for path in FOREIGN_PUSH_VARIANTS:
        for auth in (None, (USER, PASSWORD)):
            status, _ = _curl(host, path, "POST", auth=auth,
                              body=_push_body("molecule-ingest", "variant " + path))
            if 200 <= status < 300:
                bad.append((path, "login" if auth else "no login", status))
    assert not bad, bad


def test_variant_lines_did_not_arrive(host):
    ip = _container_ip(host, "loki")
    lines = [l for _, l in _loki_query(host, ip, '{job="molecule-ingest"} |= "variant"')]
    assert lines == []


def test_unknown_host_gets_no_ingest(host):
    """The ingest routers match only their own host name."""
    cmd = host.run(
        "curl -sk -o /dev/null -w '%{http_code}' -X POST --resolve other.test.drayve.local:443:127.0.0.1 "
        f"-u {USER}:{PASSWORD} --data-binary '{{}}' https://other.test.drayve.local{PUSH_PATH}"
    )
    assert not cmd.stdout.strip().startswith("2")


# === Sender: Alloy WAL ===

def _alloy_data_dir(host):
    """Host path of the volume mounted at /var/lib/alloy/data in the alloy container."""
    return host.run(
        "docker inspect alloy -f '{{range .Mounts}}{{if eq .Destination \"/var/lib/alloy/data\"}}{{.Source}}{{end}}{{end}}'"
    ).stdout.strip()


def _wal_files(host, data_dir):
    out = host.run(f"find {shlex.quote(data_dir)} -path '*wal*' -type f -size +0").stdout.split()
    return out


def test_alloy_runs_with_wal_enabled(host):
    cfg = host.file("/opt/drayve/deploy/stack/monitoring/alloy/config.alloy")
    assert cfg.contains("wal {")
    assert cfg.contains('max_segment_age = "1h"')
    assert cfg.contains("http://wal-sink:3100/loki/api/v1/push")
    cmd = host.run("docker inspect alloy -f '{{.Config.Cmd}}'").stdout
    assert "--stability.level=experimental" in cmd


def test_wal_buffers_while_target_is_down_and_delivers_when_it_is_back(host):
    """The sender's target (wal-sink) does not exist: lines go to the WAL on disk.
    Then the target appears (a throw-away Loki with that network alias) and the
    lines written BEFORE that arrive there."""
    net = host.run(
        "docker inspect alloy -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}'"
    ).stdout.split()[0]
    host.run("docker rm -f wal-marker wal-sink")  # leftovers of an aborted run
    # A marker container that logs for ~2 min, one numbered line every 3 s.
    host.check_output(
        "docker run -d --name wal-marker alpine:3.20 sh -c "
        "'i=0; while [ $i -lt 40 ]; do echo wal-marker-line-$i; i=$((i+1)); sleep 3; done; sleep 600'"
    )
    # Alloy discovers containers every 5 s; give it time to read and to fail delivering.
    data_dir = _alloy_data_dir(host)
    assert data_dir
    files = _wait(lambda: _wal_files(host, data_dir), 60)
    assert files, "WAL directory has no data while the target is down"

    sink_started_ns = time.time_ns()
    host.check_output(
        f"docker run -d --name wal-sink --network {net} --network-alias wal-sink "
        "grafana/loki:3.7.9 -config.file=/etc/loki/local-config.yaml"
    )
    assert _wait_loki_ready(host, "wal-sink", 180), "wal-sink Loki not ready"
    sink_ip = _container_ip(host, "wal-sink")

    def delivered_before_sink_existed():
        return [l for ts, l in _loki_query(host, sink_ip, '{container="wal-marker"}')
                if ts < sink_started_ns and l.startswith("wal-marker-line-")]

    lines = _wait(delivered_before_sink_existed, 240, interval=5)
    host.run("docker rm -f wal-marker wal-sink")
    assert lines, "no line written before the target existed was delivered afterwards"
