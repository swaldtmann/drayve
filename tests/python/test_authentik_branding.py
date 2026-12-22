"""Optional Authentik branding (``auth.branding`` in stack.yaml), delivered as an own blueprint.

The block renders ``authentik/blueprints/drayve-branding.yaml`` (mounted read-only into the worker at
``/blueprints/custom``), ships the logo/favicon/app-icon files into the authentik data volume
(``/data/media/public/drayve-branding/``) and lets the bootstrap re-apply the blueprint after every run.
Without the block nothing of that exists: no blueprint, no mount, no file copy, no API call.

Run: ``pytest tests/python/test_authentik_branding.py``
(schema test: needs ``jsonschema`` and either ``AUTHENTIK_BLUEPRINT_SCHEMA=<schema.json>`` or docker)
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from hosts_ctx import default_hosts
from jinja2 import Environment

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE = REPO_ROOT / "ansible" / "roles" / "authentik"
COMPOSE_DIR = REPO_ROOT / "ansible" / "templates"
SCHEMA = REPO_ROOT / "config" / "stack.schema.yaml"
VALIDATOR = REPO_ROOT / "scripts" / "validate-stack.py"
AUTHENTIK_IMAGE = "ghcr.io/goauthentik/server:2026.8.7"

BRANDING = {
    "dir": "branding/authentik",
    "title": "SW MiT \u2013 Anmeldung",
    "flow_title": "Anmeldung",
    "logo": "logo.svg",
    "favicon": "favicon.svg",
    "css": "custom.css",
    "theme": "light",
    "app_icons": {"grafana": "app-icons/grafana.svg", "landing": "app-icons/landing.svg"},
}
CSS = ':root { --ak-global--background-image: none; }\n.pf-c-login::before { content: "a \\"b\\" \'c\'"; }\n'


class _Tag:
    def __init__(self, tag, value):
        self.tag, self.value = tag, value


class BlueprintLoader(yaml.SafeLoader):
    """SafeLoader that tolerates authentik's custom tags (!Find, !Condition, ...)."""


def _construct_tag(loader, suffix, node):
    if isinstance(node, yaml.SequenceNode):
        return _Tag(suffix, loader.construct_sequence(node, deep=True))
    if isinstance(node, yaml.MappingNode):
        return _Tag(suffix, loader.construct_mapping(node, deep=True))
    return _Tag(suffix, loader.construct_scalar(node))


BlueprintLoader.add_multi_constructor("!", _construct_tag)


def _jsonable(obj):
    if isinstance(obj, _Tag):
        # Opaque placeholder: authentik resolves the tag at apply time; in conditions the schema wants booleans.
        return True
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    return obj


@pytest.fixture
def render_blueprint(ansible_jinja_env):
    env = ansible_jinja_env(ROLE / "templates")
    env.trim_blocks = True  # Ansible's template default

    def _render(branding=BRANDING, css=CSS):
        text = env.get_template("branding.yaml.j2").render(
            authentik_branding=branding, authentik_branding_css=css,
            authentik_branding_media_prefix="drayve-branding")
        return text, yaml.load(text, Loader=BlueprintLoader)

    return _render


def _entry(doc, model):
    found = [e for e in doc["entries"] if e["model"] == model]
    assert len(found) == 1, (model, doc["entries"])
    return found[0]


# --- 1. blueprint content ---------------------------------------------------------------

def test_blueprint_adjusts_the_default_brand_and_never_creates_a_second(render_blueprint):
    _, doc = render_blueprint()
    brand = _entry(doc, "authentik_brands.brand")
    assert brand["identifiers"] == {"default": True}
    assert brand["state"] == "present"
    attrs = brand["attrs"]
    assert attrs["branding_title"] == "SW MiT \u2013 Anmeldung"
    assert attrs["branding_logo"] == "drayve-branding/logo.svg"
    assert attrs["branding_favicon"] == "drayve-branding/favicon.svg"
    assert attrs["branding_custom_css"] == CSS
    assert attrs["attributes"] == {"settings": {"theme": {"base": "light"}}}
    # the stock flow background photo stays untouched unless asked for
    assert "branding_default_flow_background" not in attrs


def test_blueprint_sets_the_login_flow_title_only_on_the_existing_flow(render_blueprint):
    _, doc = render_blueprint()
    flow = _entry(doc, "authentik_flows.flow")
    assert flow["identifiers"] == {"slug": "default-authentication-flow"}
    assert flow["attrs"] == {"title": "Anmeldung"}
    assert flow["state"] == "present"


def test_app_icons_only_touch_existing_applications(render_blueprint):
    # state=present would CREATE a missing application; a condition on !Find keeps the entry out
    # when the slug does not exist, and an existing app only gets the icon attribute.
    text, doc = render_blueprint()
    apps = [e for e in doc["entries"] if e["model"] == "authentik_core.application"]
    assert {a["identifiers"]["slug"] for a in apps} == {"grafana", "landing"}
    for a in apps:
        slug = a["identifiers"]["slug"]
        assert list(a["attrs"]) == ["icon"]
        assert a["attrs"]["icon"] == f"drayve-branding/app-icons/{slug}.svg"
        (cond,) = a["conditions"]
        assert isinstance(cond, _Tag) and cond.tag == "Find"
        assert cond.value == ["authentik_core.application", ["slug", slug]]
        assert a["state"] == "present"
    assert "must_created" not in text


def test_blueprint_has_only_the_sections_that_are_set(render_blueprint):
    _, doc = render_blueprint({"dir": "b", "title": "Only title"})
    assert [e["model"] for e in doc["entries"]] == ["authentik_brands.brand"]
    assert doc["entries"][0]["attrs"] == {"branding_title": "Only title"}

    _, doc = render_blueprint({"dir": "b", "flow_title": "Hi"}, css="")
    assert [e["model"] for e in doc["entries"]] == ["authentik_flows.flow"]


def test_blueprint_survives_awkward_text(render_blueprint):
    title = 'Anmeldung: "SW" #1 \u2013 \'x\''
    _, doc = render_blueprint({"dir": "b", "title": title, "css": "c.css"}, css="a: b\n# c\n\t\"\\")
    attrs = _entry(doc, "authentik_brands.brand")["attrs"]
    assert attrs["branding_title"] == title
    assert attrs["branding_custom_css"] == "a: b\n# c\n\t\"\\"


def test_blueprint_with_nothing_to_do_is_still_valid_yaml(render_blueprint):
    _, doc = render_blueprint({"dir": "b"})
    assert doc["entries"] == []


def test_blueprint_metadata(render_blueprint):
    _, doc = render_blueprint()
    assert doc["version"] == 1
    assert doc["metadata"]["name"] == "drayve branding"


def test_blueprint_validates_against_the_authentik_schema(render_blueprint, tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    schema_file = os.environ.get("AUTHENTIK_BLUEPRINT_SCHEMA")
    if schema_file:
        schema = json.loads(Path(schema_file).read_text())
    else:
        try:
            out = subprocess.run(
                ["docker", "run", "--rm", "--entrypoint", "cat", AUTHENTIK_IMAGE, "/blueprints/schema.json"],
                capture_output=True, check=True, timeout=300).stdout
        except (OSError, subprocess.SubprocessError):
            pytest.skip("no AUTHENTIK_BLUEPRINT_SCHEMA and no docker with the authentik image")
        schema = json.loads(out)
    _, doc = render_blueprint()
    jsonschema.validate(_jsonable(doc), schema)
    # the schema is not a toy: a wrong attribute type must be rejected
    bad = _jsonable(doc)
    bad["entries"][0]["attrs"]["branding_title"] = 5
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, schema)


# --- 2. nothing without the block ---------------------------------------------------------

def _compose(ansible_jinja_env, **ctx):
    env = ansible_jinja_env(COMPOSE_DIR)
    base = {
        "crowdsec_enabled": True, "auth_provider": "authentik", "monitoring_services": {},
        "security": {}, "drayve_domain": "example.test", "drayve_hosts": default_hosts("example.test"),
    }
    return yaml.safe_load(env.get_template("docker-compose.yml.j2").render(**{**base, **ctx}))


def test_compose_has_no_blueprint_mount_without_branding(ansible_jinja_env):
    for auth in ({"provider": "authentik"}, {"provider": "authentik", "branding": {}}):
        doc = _compose(ansible_jinja_env, auth=auth)
        for svc in ("authentik-server", "authentik-worker"):
            assert doc["services"][svc]["volumes"] == ["authentik_data:/data"]
    # identical to what the template produced before the feature
    plain = _compose(ansible_jinja_env, auth={"provider": "authentik"})
    nokey = _compose(ansible_jinja_env, auth={"provider": "authentik", "admin_group": "x"})
    assert plain["services"]["authentik-worker"]["volumes"] == nokey["services"]["authentik-worker"]["volumes"]


def test_compose_mounts_the_blueprint_read_only_into_the_worker_only(ansible_jinja_env):
    doc = _compose(ansible_jinja_env, auth={"provider": "authentik", "branding": BRANDING})
    assert doc["services"]["authentik-worker"]["volumes"] == [
        "authentik_data:/data", "./authentik/blueprints:/blueprints/custom:ro"]
    assert doc["services"]["authentik-server"]["volumes"] == ["authentik_data:/data"]


def test_role_defaults_are_off_without_the_block():
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert "auth.branding | default({})" in defaults["authentik_branding"]
    env = Environment()
    enabled = env.from_string(defaults["authentik_branding_enabled"])
    for branding, want in (({}, "False"), (BRANDING, "True")):
        assert enabled.render(authentik_branding=branding) == want


def _walk(tasks):
    for t in tasks:
        yield t
        for key in ("block", "rescue", "always"):
            if key in t:
                yield from _walk(t[key])


def test_every_branding_task_is_gated():
    for name in ("main.yml", "post-deploy.yml"):
        tasks = yaml.safe_load((ROLE / "tasks" / name).read_text())
        for t in tasks:
            blob = json.dumps(t)
            if "branding" in blob.lower():
                assert "authentik_branding_enabled" in str(t.get("when", "")), (name, t.get("name"))
    main = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
    assert any(t.get("ansible.builtin.template", {}).get("src") == "branding.yaml.j2" for t in _walk(main))


def test_install_task_reports_changed_only_when_it_wrote_a_file():
    # regression: the "nothing to do" output once contained the marker (UNCHANGED contains CHANGED)
    tasks = yaml.safe_load((ROLE / "tasks" / "post-deploy.yml").read_text())
    task = next(t for t in tasks if "branding files into" in t["name"])
    marker = next(w for w in ("installed",) if w in task["changed_when"])
    cmd = task["ansible.builtin.shell"]["cmd"]
    noop = next(l for l in cmd.splitlines() if "exit 0" in l)
    assert marker not in noop
    assert marker in cmd


def test_branding_files_are_checked_on_the_controller_before_anything_is_written():
    main = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
    names = [t["name"] for t in main]
    stat_i = next(i for i, n in enumerate(names) if "branding" in n.lower() and "exist" in n.lower())
    tmpl_i = next(i for i, t in enumerate(main) if t.get("ansible.builtin.template", {}).get("src") == "branding.yaml.j2")
    assert stat_i < tmpl_i
    assert any("assert" in "".join(t) and "branding" in json.dumps(t).lower() for t in main[:tmpl_i])


# --- 3. bootstrap: re-apply after every run ---------------------------------------------------

@pytest.fixture
def load_bootstrap(ansible_jinja_env, tmp_path):
    env = ansible_jinja_env(ROLE / "templates")
    env.filters["ternary"] = lambda cond, yes, no=None: yes if cond else no
    base = dict(
        drayve_domain="example.test", drayve_hosts=default_hosts("example.test"),
        authentik_oidc_grafana_secret="d", authentik_ldap_enabled=False, authentik_ldap_host="",
        authentik_ldap_port=636, authentik_ldap_base_dn="", authentik_ldap_bind_dn="",
        authentik_ldap_sync_interval=60, authentik_ldap_start_tls=False, authentik_ldap_user_dn="ou=people",
        authentik_ldap_group_dn="ou=groups", authentik_ldap_user_filter="x", authentik_ldap_group_filter="x",
        authentik_ldap_uniqueness_field="entryUUID", authentik_ldap_group_membership_field="member",
        authentik_ldap_user_mappings=[], authentik_ldap_group_name_attr="cn", authentik_ldap_tls_ca_name="",
        authentik_admin_group="infra-admins", authentik_landing_domain="dash.example.test",
    )

    def _load(**overrides):
        path = tmp_path / "bootstrap_rendered.py"
        path.write_text(env.get_template("bootstrap.py.j2").render(**{**base, **overrides}))
        spec = importlib.util.spec_from_file_location("bootstrap_rendered", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    return _load


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s


class BlueprintApi:
    """Minimal fake of /managed/blueprints/: apply flips last_applied after ``lag`` polls."""

    def __init__(self, status="successful", lag=1, instances=1):
        self.status, self.lag, self.instances = status, lag, instances
        self.applied_at = None
        self.gets, self.posts = [], []
        self.polls_since_apply = 0

    def get(self, path):
        self.gets.append(path)
        if path.startswith("/managed/blueprints/?"):
            if not self.instances:
                return {"results": []}
            return {"results": [{"pk": "bp1", "path": "custom/drayve-branding.yaml"}]}
        assert path == "/managed/blueprints/bp1/"
        if self.applied_at is not None:
            self.polls_since_apply += 1
        done = self.applied_at is not None and self.polls_since_apply >= self.lag
        return {"pk": "bp1", "status": self.status if done else "unknown",
                "last_applied": "2026-12-19T10:00:00Z" if done else "2026-12-18T10:00:00Z"}

    def post(self, path, data):
        self.posts.append(path)
        self.applied_at = len(self.gets)
        return {}


def test_bootstrap_does_nothing_without_branding(load_bootstrap):
    b = load_bootstrap()
    api = BlueprintApi()
    b.apply_branding_blueprint(api)
    assert api.gets == [] and api.posts == []
    assert b.BRANDING_ENABLED is False


def test_bootstrap_applies_the_blueprint_and_waits_for_success(load_bootstrap, monkeypatch):
    b = load_bootstrap(authentik_branding_enabled=True)
    clock = FakeClock()
    monkeypatch.setattr(b.time, "time", clock.time)
    monkeypatch.setattr(b.time, "sleep", clock.sleep)
    api = BlueprintApi(lag=3)
    b.apply_branding_blueprint(api)
    assert api.posts == ["/managed/blueprints/bp1/apply/"]
    assert "custom%2Fdrayve-branding.yaml" in api.gets[0] or "custom/drayve-branding.yaml" in api.gets[0]


def test_bootstrap_fails_loudly_when_the_blueprint_does_not_apply(load_bootstrap, monkeypatch):
    b = load_bootstrap(authentik_branding_enabled=True)
    clock = FakeClock()
    monkeypatch.setattr(b.time, "time", clock.time)
    monkeypatch.setattr(b.time, "sleep", clock.sleep)
    with pytest.raises(RuntimeError, match="drayve-branding"):
        b.apply_branding_blueprint(BlueprintApi(status="error"), timeout=30, interval=5)


def test_bootstrap_waits_for_the_worker_to_discover_the_file(load_bootstrap, monkeypatch):
    b = load_bootstrap(authentik_branding_enabled=True)
    clock = FakeClock()
    monkeypatch.setattr(b.time, "time", clock.time)
    monkeypatch.setattr(b.time, "sleep", clock.sleep)
    with pytest.raises(RuntimeError, match="not found"):
        b.apply_branding_blueprint(BlueprintApi(instances=0), timeout=30, interval=5)


# --- 4. stack.yaml validation ---------------------------------------------------------------------

@pytest.fixture(scope="module")
def validate():
    spec = importlib.util.spec_from_file_location("validate_stack", VALIDATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def _validate(branding, tmp_path=None):
        cfg = {
            "drayve_version": "0.1.0",
            "stack": {"name": "t", "domain": "example.test", "acme_email": "a@example.test"},
            "provider": {"type": "manual"},
            "auth": {"provider": "authentik", "admin_group": "admins", "branding": branding},
        }
        errors, _ = mod.validate(cfg)
        return [e for e in errors if "branding" in e]

    return _validate


def test_valid_branding_block_has_no_errors(validate):
    assert validate(BRANDING) == []
    assert validate({"dir": "b"}) == []


@pytest.mark.parametrize("branding", [
    "not-a-map",
    {},
    {"title": "no dir"},
    {"dir": "/abs"},
    {"dir": "../up"},
    {"dir": "a/../b"},
    {"dir": "b", "theme": "blue"},
    {"dir": "b", "logo": "../x.svg"},
    {"dir": "b", "logo": "/x.svg"},
    {"dir": "b", "logo": "with space.svg"},
    {"dir": "b", "css": 5},
    {"dir": "b", "title": ""},
    {"dir": "b", "app_icons": ["grafana"]},
    {"dir": "b", "app_icons": {"Bad Slug": "a.svg"}},
    {"dir": "b", "app_icons": {"grafana": "../a.svg"}},
    {"dir": "b", "unknown_key": 1},
])
def test_invalid_branding_blocks_are_rejected(validate, branding):
    assert validate(branding), branding


def test_branding_only_with_authentik_provider(validate):
    spec = importlib.util.spec_from_file_location("validate_stack2", VALIDATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cfg = {
        "drayve_version": "0.1.0",
        "stack": {"name": "t", "domain": "example.test", "acme_email": "a@example.test"},
        "provider": {"type": "manual"},
        "auth": {"provider": "basic", "branding": {"dir": "b"}},
    }
    errors, _ = mod.validate(cfg)
    assert any("auth.branding" in e and "authentik" in e for e in errors), errors


def test_schema_documents_the_block():
    schema = yaml.safe_load(SCHEMA.read_text())
    props = schema["properties"]["auth"]["properties"]["branding"]
    assert props["type"] == "object"
    assert props["required"] == ["dir"]
    assert set(props["properties"]) == {"dir", "title", "flow_title", "logo", "favicon", "css", "theme", "app_icons"}
    assert props["properties"]["theme"]["enum"] == ["light", "dark", "automatic"]
    assert props["additionalProperties"] is False


# --- 3. branding files survive a container recreate (symlink /data/media -> /media) --------

# 2026.8.7 is the image the hotfix runs on; its Dockerfile links /data/media -> /media (goauthentik/authentik#20270).
MEDIA_IMAGE = "ghcr.io/goauthentik/server:2026.8.7"
MIGRATE_SCRIPT = ROLE / "files" / "migrate-media.sh"
BRANDING_FILE = "/data/media/public/drayve-branding/logo.svg"  # authentik_branding_media_root + file, as post-deploy.yml


def _docker_available() -> bool:
    # compose is a separate plugin: the CI runner has a docker daemon but no `docker compose`
    try:
        return all(subprocess.run(["docker", *c], capture_output=True, timeout=60).returncode == 0
                   for c in (["info"], ["compose", "version"]))
    except (OSError, subprocess.SubprocessError):
        return False


@pytest.fixture
def media_stack(ansible_jinja_env, tmp_path):
    """Server storage only: the volume mounts of the rendered template, the real image, a sleeping process."""
    if not _docker_available():
        pytest.skip("docker or its compose plugin not available")
    doc = _compose(ansible_jinja_env, auth={"provider": "authentik", "branding": BRANDING}, authentik_image=MEDIA_IMAGE)
    server = doc["services"]["authentik-server"]
    volumes = server["volumes"]
    assert volumes == ["authentik_data:/data"]
    mini = {
        "name": "drayve-media-" + tmp_path.name[-12:].replace("_", "-").lower(),
        "services": {"ak": {"image": server["image"], "entrypoint": ["sleep", "infinity"], "volumes": volumes}},
        "volumes": {v.split(":")[0]: {} for v in volumes},
    }
    (tmp_path / "compose.yml").write_text(yaml.safe_dump(mini))
    cmd = ["docker", "compose", "-f", str(tmp_path / "compose.yml")]

    def run(*args, **kw):
        return subprocess.run([*cmd, *args], capture_output=True, text=True, timeout=300, **kw)

    def install_file():  # as post-deploy.yml: docker exec as the container user
        put = run("exec", "-T", "ak", "sh", "-c", 'mkdir -p "$(dirname "$1")" && cat > "$1"', "_", BRANDING_FILE,
                  input="<svg/>\n")
        assert put.returncode == 0, put.stderr

    def migrate():  # as post-deploy.yml: the script from the role, run as root inside the container
        return run("exec", "-T", "-u", "0", "ak", "sh", "-s", input=MIGRATE_SCRIPT.read_text())

    run.install_file, run.migrate = install_file, migrate
    assert run("up", "-d").returncode == 0
    try:
        yield run
    finally:
        run("down", "-v")


def test_premise_without_migration_the_file_dies_with_the_container(media_stack):
    """Documents the bug: the image's symlink points into the container layer, not into the volume."""
    media_stack.install_file()
    assert media_stack("exec", "-T", "ak", "readlink", "/data/media").stdout.strip() == "/media"
    assert media_stack("up", "-d", "--force-recreate").returncode == 0
    assert media_stack("exec", "-T", "ak", "cat", BRANDING_FILE).returncode != 0


def test_media_migration_keeps_branding_file_across_recreate(media_stack):
    media_stack.install_file()
    first = media_stack.migrate()
    assert first.returncode == 0, first.stderr
    assert first.stdout.strip() == "migrated"
    # a real directory now, owned like the image's /media (authentik 1000:1000, 755), file content intact
    stat = media_stack("exec", "-T", "ak", "sh", "-c", 'test -d /data/media && ! test -L /data/media && '
                       'stat -c "%u:%g %a" /data/media "$1"', "_", BRANDING_FILE)
    assert stat.returncode == 0, stat.stderr
    assert stat.stdout.split("\n")[:1] == ["1000:1000 755"]
    assert stat.stdout.split("\n")[1].startswith("1000:1000 ")
    assert media_stack("exec", "-T", "ak", "cat", BRANDING_FILE).stdout == "<svg/>\n"
    # second run: nothing to do
    second = media_stack.migrate()
    assert second.returncode == 0, second.stderr
    assert second.stdout.strip() == "unchanged"
    # the point of it all
    assert media_stack("up", "-d", "--force-recreate").returncode == 0
    got = media_stack("exec", "-T", "ak", "cat", BRANDING_FILE)
    assert got.stdout == "<svg/>\n", f"branding file gone after recreate: {got.stderr}"
    assert media_stack.migrate().stdout.strip() == "unchanged"


def test_media_migration_on_a_fresh_volume_without_media_dir(media_stack):
    """No symlink and no directory at all: the migration just creates it."""
    assert media_stack("exec", "-T", "ak", "sh", "-c", "rm /data/media").returncode == 0  # nothing there at all
    res = media_stack.migrate()
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "migrated"
    assert media_stack("exec", "-T", "ak", "test", "-d", "/data/media").returncode == 0
