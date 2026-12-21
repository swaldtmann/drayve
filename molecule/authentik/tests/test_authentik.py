"""Authentik integration tests — zero-touch auth stack."""
import pytest


# === Authentik containers ===

def test_authentik_server_running(host):
    """Authentik server container should be running."""
    cmd = host.run("docker ps --filter name=authentik-server --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_authentik_worker_running(host):
    """Authentik worker container should be running."""
    cmd = host.run("docker ps --filter name=authentik-worker --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_authentik_db_running(host):
    """Authentik PostgreSQL container should be running."""
    cmd = host.run("docker ps --filter name=authentik-db --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_authentik_db_healthy(host):
    """Authentik PostgreSQL should be healthy."""
    cmd = host.run("docker inspect authentik-db --format '{{.State.Health.Status}}'")
    assert cmd.stdout.strip() == "healthy"


def test_authentik_redis_running(host):
    """Authentik Redis container should be running."""
    cmd = host.run("docker ps --filter name=authentik-redis --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_authentik_redis_healthy(host):
    """Authentik Redis should be healthy."""
    cmd = host.run("docker inspect authentik-redis --format '{{.State.Health.Status}}'")
    assert cmd.stdout.strip() == "healthy"


def test_authentik_api_responds(host):
    """Authentik API should respond on port 9000."""
    # Authentik image has no curl; query via container IP from the host
    cmd = host.run(
        "curl -sf http://"
        "$(docker inspect -f '{{.NetworkSettings.Networks.drayve_default.IPAddress}}' "
        "authentik-server):9000/-/health/ready/"
    )
    assert cmd.rc == 0


# === Bootstrap ===

def test_bootstrap_script_exists(host):
    """Bootstrap script should be deployed."""
    f = host.file("/opt/drayve/deploy/stack/authentik/bootstrap/bootstrap.py")
    assert f.exists
    assert f.mode == 0o755


# === Traefik forwardAuth ===

def test_traefik_running(host):
    """Traefik should be running."""
    cmd = host.run("docker ps --filter name=traefik --format '{{.Status}}'")
    assert "Up" in cmd.stdout


def test_traefik_has_authentik_middleware(host):
    """Traefik dynamic config should have authentik forwardAuth."""
    f = host.file(
        "/opt/drayve/deploy/stack/traefik/config/dynamic/auth-authentik.yml"
    )
    assert f.exists
    assert f.contains("forwardAuth")
    assert f.contains("authentik-server:9000")
    assert f.contains("maxResponseBodySize")


def test_no_stale_auth_middleware(host):
    """No basic or none auth middleware should be present."""
    for name in ["auth-basic.yml", "auth-none.yml"]:
        f = host.file(
            f"/opt/drayve/deploy/stack/traefik/config/dynamic/{name}"
        )
        assert not f.exists, f"Stale middleware file: {name}"


# === Infrastructure ===

def test_docker_running(host):
    """Docker should be running."""
    svc = host.service("docker")
    assert svc.is_running


def test_compose_stack(host):
    """docker-compose.yml should exist and reference authentik."""
    f = host.file("/opt/drayve/deploy/stack/docker-compose.yml")
    assert f.exists
    assert f.contains("authentik-server")
    assert f.contains("authentik-worker")
    assert f.contains("authentik-db")


def test_env_file(host):
    """.env should exist with authentik secrets."""
    f = host.file("/opt/drayve/deploy/stack/.env")
    assert f.exists
    assert f.mode == 0o600
    assert f.contains("AUTHENTIK_SECRET_KEY")
    assert f.contains("AUTHENTIK_BOOTSTRAP_TOKEN")
    assert f.contains("AUTHENTIK_OIDC_GRAFANA_SECRET")


def test_landing_page(host):
    """Landing page should be deployed."""
    f = host.file("/opt/drayve/deploy/stack/landing/index.html")
    assert f.exists


def test_grafana_running(host):
    """Grafana should be running (full profile)."""
    cmd = host.run("docker ps --filter name=grafana --format '{{.Status}}'")
    assert "Up" in cmd.stdout


# === Bootstrap result ===

def test_bootstrap_api_token_active(host):
    """Bootstrap should have created a working API token."""
    cmd = host.run(
        "docker exec authentik-server python -c \""
        "import os, django; "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'authentik.root.settings'); "
        "django.setup(); "
        "from authentik.core.models import Token; "
        "t = Token.objects.get(identifier='drayve-bootstrap'); "
        "print(t.key)\""
    )
    assert cmd.rc == 0
    assert len(cmd.stdout.strip()) >= 10


def test_bootstrap_grafana_oidc_provider(host):
    """Bootstrap should have created the Grafana OIDC provider."""
    ip = host.run(
        "docker inspect -f '{{.NetworkSettings.Networks.drayve_default.IPAddress}}' "
        "authentik-server"
    ).stdout.strip()
    token = host.run(
        "docker exec authentik-server python -c \""
        "import os, django; "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'authentik.root.settings'); "
        "django.setup(); "
        "from authentik.core.models import Token; "
        "print(Token.objects.get(identifier='drayve-bootstrap').key)\""
    ).stdout.strip()
    cmd = host.run(
        "curl -sf -H 'Authorization: Bearer %s' "
        "http://%s:9000/api/v3/providers/oauth2/?name=grafana" % (token, ip)
    )
    assert cmd.rc == 0
    assert '"client_id":"grafana"' in cmd.stdout.replace(" ", "")


def test_bootstrap_admin_mfa_enrollment_stage(host):
    """Admins without a device must set up TOTP: own validate stage with not_configured_action=configure."""
    ip = host.run(
        "docker inspect -f '{{.NetworkSettings.Networks.drayve_default.IPAddress}}' "
        "authentik-server"
    ).stdout.strip()
    token = host.run(
        "docker exec authentik-server python -c \""
        "import os, django; "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'authentik.root.settings'); "
        "django.setup(); "
        "from authentik.core.models import Token; "
        "print(Token.objects.get(identifier='drayve-bootstrap').key)\""
    ).stdout.strip()
    cmd = host.run(
        "curl -sf -H 'Authorization: Bearer %s' "
        "'http://%s:9000/api/v3/stages/authenticator/validate/?name=drayve-admin-mfa-enroll'"
        % (token, ip)
    )
    assert cmd.rc == 0
    out = cmd.stdout.replace(" ", "")
    assert '"not_configured_action":"configure"' in out


def test_grafana_authorize_request_not_invalid(host):
    """Authorize request against the Grafana provider must reach login, not invalid_request.

    authentik >= 2026.2 rejects providers created without grant_types.
    """
    ip = host.run(
        "docker inspect -f '{{.NetworkSettings.Networks.drayve_default.IPAddress}}' "
        "authentik-server"
    ).stdout.strip()
    cmd = host.run(
        "curl -s -o /dev/null -D - --max-time 30 "
        "'http://%s:9000/application/o/authorize/?client_id=grafana"
        "&response_type=code&scope=openid"
        "&redirect_uri=https%%3A%%2F%%2Fgrafana.test.drayve.local%%2Flogin%%2Fgeneric_oauth'" % ip
    )
    out = cmd.stdout.lower()
    assert "invalid_request" not in out
    # login redirect to the flow executor (or the flow page itself)
    status_line = out.split("\n")[0]
    assert ("location:" in out and "/if/flow/" in out) or " 200 " in status_line


@pytest.mark.parametrize("name", ["grafana.test.drayve.local", "test.drayve.local"])
def test_outpost_path_routed_to_outpost(host, name):
    """Traefik v3 rule must send /outpost.goauthentik.io/ to the outpost (204), also on the apex.

    The v2 `{subdomain:...}` HostRegexp matched nothing, so the path fell through to the
    app router and its forwardAuth middleware (302 to login).
    """
    out = host.run(
        "curl -sk -o /dev/null -w '%%{http_code}' --max-time 30 "
        "--resolve %s:443:127.0.0.1 https://%s/outpost.goauthentik.io/ping" % (name, name)
    ).stdout.strip()
    assert out == "204"


def test_bootstrap_proxy_providers(host):
    """Bootstrap should have created proxy providers (whoami, landing, traefik)."""
    ip = host.run(
        "docker inspect -f '{{.NetworkSettings.Networks.drayve_default.IPAddress}}' "
        "authentik-server"
    ).stdout.strip()
    token = host.run(
        "docker exec authentik-server python -c \""
        "import os, django; "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'authentik.root.settings'); "
        "django.setup(); "
        "from authentik.core.models import Token; "
        "print(Token.objects.get(identifier='drayve-bootstrap').key)\""
    ).stdout.strip()
    cmd = host.run(
        "curl -sf -H 'Authorization: Bearer %s' "
        "http://%s:9000/api/v3/providers/proxy/?page_size=50" % (token, ip)
    )
    assert cmd.rc == 0
    for name in ["whoami", "landing", "traefik-dashboard"]:
        assert name in cmd.stdout, f"Proxy provider '{name}' not found"


def test_bootstrap_applications(host):
    """Bootstrap should have created applications.

    Uses Django ORM directly — the Authentik REST API returns large nested
    provider_obj per application, which gets truncated by the SSH/Testinfra
    transport layer when piped through curl | python3.
    """
    cmd = host.run(
        "docker exec authentik-server python -c \""
        "import os, django; "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'authentik.root.settings'); "
        "django.setup(); "
        "from authentik.core.models import Application; "
        "slugs = list(Application.objects.values_list('slug', flat=True)); "
        "print(' '.join(slugs))\""
    )
    assert cmd.rc == 0, f"Django ORM query failed: {cmd.stderr}"
    found = cmd.stdout.strip().split()
    for slug in ["whoami", "landing", "grafana", "traefik-dashboard"]:
        assert slug in found, f"Application '{slug}' not found (got: {found})"


def test_bootstrap_embedded_outpost(host):
    """Embedded outpost should have proxy providers assigned."""
    ip = host.run(
        "docker inspect -f '{{.NetworkSettings.Networks.drayve_default.IPAddress}}' "
        "authentik-server"
    ).stdout.strip()
    token = host.run(
        "docker exec authentik-server python -c \""
        "import os, django; "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'authentik.root.settings'); "
        "django.setup(); "
        "from authentik.core.models import Token; "
        "print(Token.objects.get(identifier='drayve-bootstrap').key)\""
    ).stdout.strip()
    cmd = host.run(
        "curl -sf -H 'Authorization: Bearer %s' "
        "http://%s:9000/api/v3/outposts/instances/?page_size=50" % (token, ip)
    )
    assert cmd.rc == 0
    assert "Embedded" in cmd.stdout
    assert '"providers"' in cmd.stdout


# === Grafana OIDC config ===

def test_grafana_oidc_configured(host):
    """Grafana should have OIDC auth configured via env."""
    f = host.file("/opt/drayve/deploy/stack/.env")
    assert f.contains("AUTHENTIK_OIDC_GRAFANA_SECRET")


# === Container memory limits ===

def test_container_memory_limits(host):
    """Key containers should have memory limits set."""
    for name in ["authentik-server", "authentik-worker", "authentik-db", "traefik"]:
        cmd = host.run(
            "docker inspect %s --format '{{.HostConfig.Memory}}'" % name
        )
        assert cmd.rc == 0
        mem = int(cmd.stdout.strip())
        assert mem > 0, f"Container '{name}' has no memory limit"


# === CrowdSec integration ===

def test_crowdsec_running(host):
    """CrowdSec should be running and healthy."""
    cmd = host.run("docker inspect crowdsec --format '{{.State.Health.Status}}'")
    assert cmd.stdout.strip() == "healthy"


def test_crowdsec_traefik_bouncer(host):
    """CrowdSec should have a bouncer registered."""
    cmd = host.run("docker exec crowdsec cscli bouncers list -o raw")
    assert cmd.rc == 0
    # At least one bouncer should be registered
    assert "traefik" in cmd.stdout.lower() or len(cmd.stdout.strip().split("\n")) > 1


# === Branding (auth.branding in molecule.yml: own blueprint + files) ===

def _authentik_ip(host):
    return host.run(
        "docker inspect -f '{{.NetworkSettings.Networks.drayve_default.IPAddress}}' "
        "authentik-server"
    ).stdout.strip()


def _api_get(host, path, token=None):
    """GET an authentik API path from the host; returns parsed JSON."""
    import json
    auth = "-H 'Authorization: Bearer %s' " % token if token else ""
    cmd = host.run("curl -sf %shttp://%s:9000%s" % (auth, _authentik_ip(host), path))
    assert cmd.rc == 0, "GET %s failed: %s" % (path, cmd.stderr)
    return json.loads(cmd.stdout)


def _bootstrap_token(host):
    return host.run(
        "docker exec authentik-server python -c \""
        "import os, django; "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'authentik.root.settings'); "
        "django.setup(); "
        "from authentik.core.models import Token; "
        "print(Token.objects.get(identifier='drayve-bootstrap').key)\""
    ).stdout.strip()


def test_branding_blueprint_only_in_worker(host):
    """Own blueprint is mounted read-only into the worker, not into the server."""
    cmd = host.run("docker exec authentik-worker cat /blueprints/custom/drayve-branding.yaml")
    assert cmd.rc == 0
    assert "drayve branding test" in cmd.stdout
    cmd = host.run("docker exec authentik-server ls /blueprints/custom")
    assert cmd.rc != 0


def test_branding_blueprint_applied_successfully(host):
    token = _bootstrap_token(host)
    res = _api_get(host, "/api/v3/managed/blueprints/?path=custom%2Fdrayve-branding.yaml", token)["results"]
    assert len(res) == 1
    assert res[0]["status"] == "successful"


def test_branding_default_brand_adjusted_not_duplicated(host):
    token = _bootstrap_token(host)
    brands = _api_get(host, "/api/v3/core/brands/", token)["results"]
    defaults = [b for b in brands if b["default"]]
    assert len(defaults) == 1
    assert len(brands) == 1
    brand = defaults[0]
    assert brand["branding_title"] == "drayve branding test"
    assert brand["attributes"]["settings"]["theme"]["base"] == "light"
    assert "drayve molecule branding fixture" in brand["branding_custom_css"]


def test_branding_current_brand_theme_and_logo(host):
    cur = _api_get(host, "/api/v3/core/brands/current/")
    assert cur["branding_title"] == "drayve branding test"
    assert cur["ui_theme"] == "light"
    assert "/files/media/public/drayve-branding/logo.svg" in cur["branding_logo"]
    cmd = host.run(
        "curl -s -o /dev/null -w '%%{http_code}' http://%s:9000%s" % (_authentik_ip(host), cur["branding_logo"])
    )
    assert cmd.stdout.strip() == "200"


def test_branding_login_flow_title(host):
    token = _bootstrap_token(host)
    flow = _api_get(host, "/api/v3/flows/instances/default-authentication-flow/", token)
    assert flow["title"] == "drayve login"


def test_branding_app_icons_only_on_existing_apps(host):
    # Django ORM instead of /api/v3/core/applications/: the REST list filters by
    # policy access (akadmin is not in admin_group, no LDAP here), so apps can be
    # missing there although they exist; the ORM lists all (like test_bootstrap_applications).
    cmd = host.run(
        "docker exec authentik-server python -c \""
        "import os, django; "
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'authentik.root.settings'); "
        "django.setup(); "
        "from authentik.core.models import Application; "
        "print(';'.join('%s=%s' % (a.slug, a.meta_icon) for a in Application.objects.all()))\""
    )
    assert cmd.rc == 0, f"Django ORM query failed: {cmd.stderr}"
    by_slug = dict(item.split("=", 1) for item in cmd.stdout.strip().split(";") if item)
    assert by_slug["grafana"] == "drayve-branding/app-icons/grafana.svg"
    assert by_slug["landing"] == "drayve-branding/app-icons/landing.svg"
    assert by_slug["whoami"] == ""


def test_branding_logo_survives_server_recreate(host):
    """/data/media is a real directory in the volume (migrated from the image's symlink): the logo outlives the container."""
    assert host.run("docker exec authentik-server test -d /data/media && ! docker exec authentik-server test -L /data/media").rc == 0
    cur = _api_get(host, "/api/v3/core/brands/current/")
    url = "http://%s:9000%s" % (_authentik_ip(host), cur["branding_logo"])
    recreate = host.run("cd /opt/drayve/deploy/stack && docker compose up -d --force-recreate authentik-server")
    assert recreate.rc == 0, recreate.stderr
    code = ""
    for _ in range(60):
        code = host.run("curl -s -o /dev/null -w '%%{http_code}' %s" % url).stdout.strip()
        if code == "200":
            break
        host.run("sleep 5")
    assert code == "200"
