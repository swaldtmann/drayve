"""``monitoring_log_mask_ips``: Alloy replaces IP addresses in log lines by ``[ip]``
before they leave the host.

1. Rendering: off = byte-identical to v0.18.1, on = every source goes through the
   masking component, nothing reaches ``loki.write`` directly.
2. Key handling: default, role assert, ``validate-stack``, schema, docs.
3. The expressions themselves, replayed with Python's ``re`` (fast, no Docker). They
   use only syntax that means the same in RE2.
4. Behaviour (needs Docker, skipped without): the pinned Alloy image reads container
   logs and a log file, a second Alloy plays Loki and prints what really arrives,
   directly and through the write-ahead log. Internal Docker network, no internet.

Run: ``pytest tests/python/test_alloy_mask_ips.py``
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE = REPO_ROOT / "ansible" / "roles" / "monitoring"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
GROUP_VARS = REPO_ROOT / "ansible" / "inventory" / "group_vars" / "all" / "vars.yml"
KEY = "monitoring_log_mask_ips"

# line -> what must arrive
MASKED = [
    # IPv4
    ("203.0.113.9", "[ip]"),
    ("client 203.0.113.9 connected", "client [ip] connected"),
    ("from 203.0.113.9:51234, 200 OK", "from [ip]:51234, 200 OK"),
    ('{"remote":"203.0.113.9","port":443}', '{"remote":"[ip]","port":443}'),
    ('{"addr":"203.0.113.9:443"}', '{"addr":"[ip]:443"}'),
    ("a=203.0.113.9 b=198.51.100.7 c=10.0.0.5", "a=[ip] b=[ip] c=[ip]"),
    ("X-Forwarded-For: 203.0.113.9, 198.51.100.7,192.168.1.4", "X-Forwarded-For: [ip], [ip],[ip]"),
    ("allow 10.8.0.0/24", "allow [ip]/24"),
    ("ip_203.0.113.9_x", "ip_[ip]_x"),
    ("\x1b[32m203.0.113.9\x1b[0m", "\x1b[32m[ip]\x1b[0m"),
    (r"msg=\"a\n203.0.113.9\"", r"msg=\"a\n[ip]\""),
    ("?ip=%20203.0.113.9%2C", "?ip=%[ip]%2C"),
    ("9.113.0.203.in-addr.arpa", "[ip].in-addr.arpa"),
    # IPv6
    ("2a01:04f8:0000:0001:0000:0000:0000:0001", "[ip]"),
    ("from 2a01:4f8:1:2:3:4:5:6 ok", "from [ip] ok"),
    ("from 2A01:4F8:1:2:3:4:5:6 ok", "from [ip] ok"),
    ("from 2a01:4f8::1 ok", "from [ip] ok"),
    ("from 2a01::1 ok", "from [ip] ok"),
    ("from 2a01:4f8:c0c:1234:: ok", "from [ip] ok"),
    ("route 2a01::/32", "route [ip]/32"),
    ("from [2a01:4f8::1]:443 ok", "from [[ip]]:443 ok"),
    ("from [2a01:4f8:1:2:3:4:5:6]:51234 ok", "from [[ip]]:51234 ok"),
    ('{"ip":"2a01:4f8::1","n":1}', '{"ip":"[ip]","n":1}'),
    ("X-Forwarded-For: 2a01:4f8::1, 2a01:4f8::2,203.0.113.9,::1,::1", "X-Forwarded-For: [ip], [ip],[ip],[ip],[ip]"),
    ("from ::ffff:1.2.3.4 ok", "from [ip] ok"),
    ("from [::ffff:1.2.3.4]:443 ok", "from [[ip]]:443 ok"),
    ("from ::ffff:cb00:7109 ok", "from [ip] ok"),
    ("from 64:ff9b::203.0.113.9 ok", "from [ip] ok"),
    ("from fe80::1%eth0 ok", "from [ip]%eth0 ok"),
    ("::1", "[ip]"),
    ("remote:2a01:4f8:1:2:3:4:5:6", "remote:[ip]"),
    ("interface:2a01:4f8::1", "interface:[ip]"),
    ("ip_2a01:4f8::1", "ip_[ip]"),
    ("\x1b[32m2a01:4f8::1\x1b[0m", "\x1b[32m[ip]\x1b[0m"),
    (r"msg=\"a\n2a01:4f8:1:2:3:4:5:6\"", r"msg=\"a\n[ip]\""),
    ("%5B2a01:4f8::1%5D", "%5B[ip]%5D"),
    # Docker splits log lines at 16 KiB; this address lies across the cut
    ("x" * 16379 + " 203.0.113.9 end", "x" * 16379 + " [ip] end"),
    # four-part versions may go too
    ("Chrome/143.0.0.0 Safari", "Chrome/[ip] Safari"),
]

KEPT = [
    "12:34:56 started",
    "2026-12-26T12:34:56.123456Z level=info",
    "2026-12-26 12:34:56,789 INFO",
    '[26/Dec/2026:12:34:56 +0100] "GET / HTTP/2.0" 200',
    "26.12.2026 12:34:56",
    "mac aa:bb:cc:dd:ee:ff up",
    "mac 02-42-AC-11-00-02 up",
    "commit a45fd30b7706e75009b71734a45fd30b7706e750",
    "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "id 550e8400-e29b-41d4-a716-446655440000",
    "drayve v0.18.1 (go1.25.3)",
    "took 1.234s, load 0.12 0.34 0.56",
    "container:8080:80",
    "std::fs module::init foo::bar",
    "SELECT 1::text, now()::date",
]

CORPUS = MASKED + [(line, line) for line in KEPT]

PROFILES = {
    "light": {
        "_alloy_loki_url": "https://loki-in.example.org/loki/api/v1/push",
        "_alloy_loki_basic_auth_user": "sender",
        "_alloy_host_label": "sender",
        "_alloy_loki_wal_max_age": "48h",
        "monitoring_extra_log_files": [
            {"job": "kedge", "path": "/var/log/kedge.log"},
            {"job": "cron", "path": "/var/log/cron*.log"},
        ],
    },
    "full": {
        "_alloy_loki_url": "http://loki:3100/loki/api/v1/push",
        "_alloy_loki_basic_auth_user": "",
        "_alloy_host_label": "",
        "_alloy_loki_wal_max_age": "",
        "monitoring_extra_log_files": [],
    },
}


@pytest.fixture
def render(ansible_jinja_env):
    def _render(directory=ROLE / "templates", name="alloy-config.alloy.j2", **ctx):
        env = ansible_jinja_env(directory, strict=True)
        env.trim_blocks = True  # Ansible's template module default
        return env.get_template(name).render(**ctx)

    return _render


# ---- 1) rendering -----------------------------------------------------------


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("switch", [{}, {KEY: False}], ids=["unset", "false"])
def test_off_is_byte_identical_to_the_config_before_the_switch(render, profile, switch):
    before = render(FIXTURES, "alloy-config.alloy.j2.pre-mask", **PROFILES[profile])
    assert render(**PROFILES[profile], **switch) == before


@pytest.mark.parametrize("profile", PROFILES)
def test_on_sends_every_source_through_the_masking_component(render, profile):
    rendered = render(**PROFILES[profile], **{KEY: True})
    sources = re.findall(r'^loki\.source\.\w+ "\w+" \{\n(.*?)^\}', rendered, re.M | re.S)
    assert len(sources) == 1 + len(PROFILES[profile]["monitoring_extra_log_files"])
    for body in sources:
        assert re.findall(r"forward_to\s*=\s*(.*)", body) == ["[loki.process.mask_ips.receiver]"]
    # The masking component is the only one that talks to loki.write.
    assert rendered.count("loki.write.default.receiver") == 1
    process = re.search(r'^loki\.process "mask_ips" \{\n(.*?)^\}', rendered, re.M | re.S).group(1)
    assert "forward_to = [loki.write.default.receiver]" in process


# ---- 2) key handling --------------------------------------------------------


def _load_validator():
    spec = importlib.util.spec_from_file_location("validate_stack_mask", REPO_ROOT / "scripts" / "validate-stack.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _errors(**extra):
    cfg = {
        "drayve_version": "0.1.0",
        "stack": {"name": "s", "domain": "s.example.org", "acme_email": "ops@example.org"},
        "monitoring": {"profile": "full"},
        **extra,
    }
    return _load_validator().validate(cfg)[0]


@pytest.mark.parametrize("value", ["yes", "true", "false", "", 1, 0, None, [True]])
def test_validate_stack_refuses_a_non_boolean(value):
    assert any(KEY in e and "boolean" in e for e in _errors(**{KEY: value}))


@pytest.mark.parametrize("value", [True, False])
def test_validate_stack_accepts_booleans(value):
    assert _errors(**{KEY: value}) == []


def test_default_is_off():
    assert yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())[KEY] is False


def test_role_refuses_a_non_boolean_before_the_config_is_written():
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
    names = [t["name"] for t in tasks]
    check = [i for i, t in enumerate(tasks) if KEY in str(t.get("ansible.builtin.assert", {}).get("that"))]
    assert len(check) == 1
    assert check[0] < names.index("Deploy Alloy config")
    assert "is boolean" in str(tasks[check[0]]["ansible.builtin.assert"]["that"])


def test_schema_documents_the_switch():
    prop = yaml.safe_load((REPO_ROOT / "config" / "stack.schema.yaml").read_text())["properties"][KEY]
    assert prop["type"] == "boolean"
    assert prop["default"] is False


def test_docs_say_that_local_container_logs_stay_unchanged():
    rows = [l for l in (REPO_ROOT / "docs" / "configuration.md").read_text().splitlines() if l.startswith(f"| `{KEY}`")]
    assert len(rows) == 1
    assert "docker logs" in rows[0] and "unchanged" in rows[0]


# ---- 3) the expressions, without Docker -------------------------------------


def _mask(rendered: str, line: str) -> str:
    """stage.replace: every capture group of every match becomes the replacement."""
    stages = re.findall(r"stage\.replace \{\s*expression = `([^`]*)`\s*replace\s*=\s*\"([^\"]*)\"\s*\}", rendered)
    assert stages, "no stage.replace in the config"
    for expression, replacement in stages:
        assert not re.search(r"\(\?[=!<]", expression), "RE2 has no lookaround"
        out, pos = "", 0
        for m in re.finditer(expression, line, re.ASCII):
            for group in range(1, m.re.groups + 1):
                if m.start(group) >= 0:
                    out += line[pos : m.start(group)] + replacement
                    pos = m.end(group)
        line = out + line[pos:]
    return line


@pytest.mark.parametrize("line, expected", CORPUS)
def test_expressions(render, line, expected):
    assert _mask(render(**PROFILES["light"], **{KEY: True}), line) == expected


# ---- 4) behaviour with the pinned image -------------------------------------

needs_docker = pytest.mark.skipif(
    shutil.which("docker") is None or subprocess.run(["docker", "info"], capture_output=True).returncode != 0,
    reason="docker daemon required",
)

RECEIVER = """
loki.source.api "in" {
  http {
    listen_address = "0.0.0.0"
    listen_port    = 3100
  }
  forward_to = [loki.echo.out.receiver]
}

loki.echo "out" { }
"""


def _docker(*args: str, check: bool = True) -> str:
    res = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    assert not check or res.returncode == 0, f"docker {args}: {res.stdout}{res.stderr}"
    return res.stdout + res.stderr


def _alloy_image() -> str:
    return yaml.safe_load(GROUP_VARS.read_text())["alloy_image"]


@needs_docker
@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("masked", [False, True], ids=["off", "on"])
def test_alloy_validate(render, tmp_path, profile, masked):
    (tmp_path / "config.alloy").write_text(render(**PROFILES[profile], **{KEY: masked}))
    (tmp_path / "loki-basic-auth-password").write_text("x")
    level = ["--stability.level=experimental"] if PROFILES[profile]["_alloy_loki_wal_max_age"] else []
    _docker(
        "run", "--rm", "--network", "none", "-v", f"{tmp_path}:/etc/alloy:ro",
        _alloy_image(), "validate", *level, "/etc/alloy/config.alloy",
    )  # fmt: skip


class Lab:
    """Internal network, an emitter container, Alloy senders and Alloy as fake Loki."""

    def __init__(self, render, tmp_path):
        self.render, self.tmp, self.id = render, tmp_path, f"drayve-mask-{uuid.uuid4().hex[:8]}"
        self.containers: list[str] = []
        _docker("network", "create", "--internal", self.id)

    def run(self, name: str, *args: str) -> str:
        full = f"{self.id}-{name}"
        self.containers.append(full)
        _docker("run", "-d", "--name", full, "--network", self.id, *args)
        return full

    def emit(self, lines: list[str]) -> None:
        logs = self.tmp / "logs"
        logs.mkdir()
        (logs / "extra.log").write_text("".join(f"{line}\n" for line in lines))
        self.run(
            "emitter", "--label", f"drayve-mask={self.id}", "-v", f"{logs}:/logs:ro",
            "--entrypoint", "sh", _alloy_image(), "-c", "cat /logs/extra.log; sleep 600",
        )  # fmt: skip

    def receiver(self, name: str) -> str:
        (self.tmp / f"{name}.alloy").write_text(RECEIVER)
        return self.run(
            name, "-v", f"{self.tmp / name}.alloy:/etc/alloy/config.alloy:ro",
            _alloy_image(), "run", "--stability.level=experimental", "/etc/alloy/config.alloy",
        )  # fmt: skip

    def sender(self, name: str, target: str, masked: bool, wal: str) -> str:
        config = self.render(
            _alloy_loki_url=f"http://{self.id}-{target}:3100/loki/api/v1/push",
            _alloy_loki_basic_auth_user="",
            _alloy_host_label=name,
            _alloy_loki_wal_max_age=wal,
            monitoring_extra_log_files=[{"job": "extra", "path": "/var/log/extra.log"}],
            **{KEY: masked},
        )
        # Docker API without the socket proxy, and ONLY our emitter: never read
        # the logs of other containers on the machine that runs the tests.
        config = config.replace("tcp://docker-socket-proxy:2375", "unix:///var/run/docker.sock")
        head = 'discovery.docker "containers" {\n'
        assert config.count(head) == 1
        config = config.replace(
            head, head + f'  filter {{\n    name   = "label"\n    values = ["drayve-mask={self.id}"]\n  }}\n'
        )
        (self.tmp / f"{name}.alloy").write_text(config)
        return self.run(
            name, "-v", f"{self.tmp / name}.alloy:/etc/alloy/config.alloy:ro",
            "-v", f"{self.tmp / 'logs'}:/var/log:ro", "-v", "/var/run/docker.sock:/var/run/docker.sock:ro",
            _alloy_image(), "run", "--storage.path=/var/lib/alloy/data",
            *(["--stability.level=experimental"] if wal else []), "/etc/alloy/config.alloy",
        )  # fmt: skip

    def close(self) -> None:
        for name in self.containers:
            _docker("rm", "-f", "-v", name, check=False)
        _docker("network", "rm", self.id, check=False)


def _received(receiver: str) -> list[tuple[dict, str]]:
    """(labels, line) of every entry the fake Loki printed."""
    out = []
    value = r'("(?:[^"\\]|\\.)*"|\S+)'
    for row in _docker("logs", receiver).splitlines():
        m = re.search(rf"component_id=loki\.echo\.out labels={value} entry={value} entry_timestamp=", row)
        if m:
            # Go quoting (\x1b, \u00e4, \") reads as a Python literal.
            labels, entry = (ast.literal_eval(g) if g.startswith('"') else g for g in m.groups())
            out.append((dict(re.findall(r'(\w+)="([^"]*)"', labels)), entry))
    return out


def _wait(what: str, condition, timeout: int = 60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = condition()
        if value:
            return value
        time.sleep(1)
    raise AssertionError(f"timeout: {what}")


def _lines(receiver: str, host: str, file: bool, count: int) -> list[str]:
    def complete():
        got = [e for labels, e in _received(receiver) if labels["host"] == host and ("job" in labels) is file]
        return got if len(got) >= count else None

    return _wait(f"{count} lines from {host} (file={file})", complete)


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    from jinja2 import Environment, FileSystemLoader

    env = Environment(
        loader=FileSystemLoader(str(ROLE / "templates")), trim_blocks=True, keep_trailing_newline=True
    )
    env.filters["to_json"] = json.dumps
    lab = Lab(env.get_template("alloy-config.alloy.j2").render, tmp_path_factory.mktemp("mask"))
    try:
        lab.emit([line for line, _ in CORPUS])
        lab.up = lab.receiver("loki-up")
        lab.sender("direct-on", "loki-up", True, "")
        lab.sender("direct-off", "loki-up", False, "")
        # The receiver of the WAL senders does not exist yet: lines wait on disk.
        lab.wal = {name: lab.sender(name, "loki-late", name == "wal-on", "1h") for name in ("wal-on", "wal-off")}
        yield lab
    finally:
        lab.close()


@needs_docker
@pytest.mark.parametrize("file", [False, True], ids=["container-log", "extra-file"])
def test_nothing_but_masked_lines_arrives(lab, file):
    got = _lines(lab.up, "direct-on", file, len(CORPUS))
    assert got == [expected for _, expected in CORPUS]


@needs_docker
@pytest.mark.parametrize("file", [False, True], ids=["container-log", "extra-file"])
def test_control_without_the_switch_lines_arrive_unchanged(lab, file):
    assert _lines(lab.up, "direct-off", file, len(CORPUS)) == [line for line, _ in CORPUS]


@needs_docker
def test_labels_carry_no_address(lab):
    _lines(lab.up, "direct-on", True, len(CORPUS))
    seen = {}
    for labels, _ in _received(lab.up):
        for name, value in labels.items():
            seen.setdefault(name, set()).add(value)
    assert set(seen) <= {"container", "service", "host", "job", "filename", "service_name"}, seen
    assert not [v for values in seen.values() for v in values if re.search(r"\d+(\.\d+){3}|::", v)]


@needs_docker
def test_wal_holds_and_delivers_only_masked_lines(lab):
    def on_disk(name: str, text: str) -> int:
        cmd = ["docker", "exec", lab.wal[name], "grep", "-rahoF", text, "/var/lib/alloy/data"]
        return subprocess.run(cmd, capture_output=True, check=False).stdout.count(b"\n")

    # The last corpus line of both sources on disk = everything before it was processed.
    for name in lab.wal:
        _wait(f"WAL of {name} filled", lambda name=name: on_disk(name, KEPT[-1]) >= 2)
    for address in ("203.0.113.9", "2a01:4f8", "::ffff"):
        assert on_disk("wal-off", address), "control: the unmasked WAL must show the address"
        assert not on_disk("wal-on", address)

    late = lab.receiver("loki-late")
    for file in (False, True):
        assert _lines(late, "wal-on", file, len(CORPUS)) == [expected for _, expected in CORPUS]
        assert _lines(late, "wal-off", file, len(CORPUS)) == [line for line, _ in CORPUS]
