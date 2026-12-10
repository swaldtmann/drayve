#!/usr/bin/env python3
"""Validate a stack.yaml against the Drayve schema."""

import importlib.util
import sys
import yaml
import re
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA_PATH = "config/stack.schema.yaml"

ENUMS = {
    "drayve_version": ["0.1.0"],
    "provider.type": ["hetzner", "manual"],
    "auth.provider": ["none", "basic", "authelia", "authelia_remote", "authentik", "authentik_remote"],
    "monitoring.profile": ["full", "light", "none"],
    "secrets.mode": ["quickstart", "sops"],
    "backup.target": ["kedge", "local", "sftp"],
}

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]*$")
PLACEHOLDER_EMAILS = {"you@example.com", "admin@example.com", ""}
MODE_PATTERN = re.compile(r"^0?[0-7]{3,4}$")
# FQDN, lowercase, at least two labels, no scheme/port/path (see `hosts:` in the schema).
HOSTNAME_PATTERN = re.compile(
    r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)
HOST_KEYS = ("auth", "grafana", "traefik", "ldap", "landing")
HTTPS_URL_PATTERN = re.compile(r"""^https://[^\s"']+$""")


def _load_auth_checks():
    """Load the auth rules shared with ansible/tasks/auth_preflight.yml."""
    path = (
        Path(__file__).resolve().parent.parent
        / "ansible" / "playbooks" / "filter_plugins" / "drayve_auth.py"
    )
    spec = importlib.util.spec_from_file_location("drayve_auth", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.check_auth, module.check_trusted_proxies


check_auth, check_trusted_proxies = _load_auth_checks()


def get_nested(data, path):
    """Get a value from nested dict by dot-path."""
    keys = path.split(".")
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def validate(config):
    errors = []
    warnings = []

    # Required: drayve_version
    if "drayve_version" not in config:
        errors.append("Missing required field: drayve_version")
    elif str(config["drayve_version"]) not in ENUMS["drayve_version"]:
        errors.append(
            f"Invalid drayve_version: '{config['drayve_version']}' "
            f"(allowed: {ENUMS['drayve_version']})"
        )

    # Required: stack.name, stack.domain
    stack = config.get("stack")
    if not isinstance(stack, dict):
        errors.append("Missing required section: stack")
    else:
        if "name" not in stack:
            errors.append("Missing required field: stack.name")
        elif not NAME_PATTERN.match(str(stack["name"])):
            errors.append(
                f"Invalid stack.name: '{stack['name']}' "
                f"(must match ^[a-z][a-z0-9-]*$)"
            )
        if "domain" not in stack:
            errors.append("Missing required field: stack.domain")

    # Enum validations
    for path, allowed in ENUMS.items():
        if path == "drayve_version":
            continue
        val = get_nested(config, path)
        if val is not None and str(val) not in allowed:
            errors.append(f"Invalid {path}: '{val}' (allowed: {allowed})")

    # acme_email: warn if missing or placeholder
    acme_email = get_nested(config, "stack.acme_email") or ""
    if str(acme_email).strip() in PLACEHOLDER_EMAILS:
        warnings.append(
            "stack.acme_email is empty or a placeholder — "
            "Let's Encrypt will reject certificate requests without a valid email"
        )

    # hosts: optional FQDN overrides of the built-in service hostnames
    hosts = config.get("hosts")
    if hosts is not None and not isinstance(hosts, dict):
        errors.append("hosts must be a mapping of service name to FQDN")
        hosts = None
    for key, value in (hosts or {}).items():
        if key not in HOST_KEYS:
            errors.append(f"Unknown hosts.{key} (allowed: {', '.join(HOST_KEYS)})")
        elif value in (None, ""):
            continue
        elif not HOSTNAME_PATTERN.match(str(value)):
            errors.append(
                f"Invalid hosts.{key}: '{value}' (lowercase FQDN like auth.example.org, "
                "no scheme, port or path)"
            )
    hosts = hosts or {}

    def effective_host(key, domain_fallback=None):
        """hosts.<key>, else the default <key>.<stack.domain> (same rule as drayve_hosts)."""
        domain = get_nested(config, "stack.domain") or domain_fallback
        return hosts.get(key) or (f"{key}.{domain}" if domain else None)

    # lldap only with authelia
    auth = config.get("auth", {})
    if auth is None:
        auth = {}
    elif not isinstance(auth, dict):
        errors.extend(check_auth(auth)[0])
        auth = {}
    if auth.get("lldap") and auth.get("provider", "basic") != "authelia":
        errors.append(
            "auth.lldap=true requires auth.provider=authelia"
        )

    # auth.ldap only with authentik
    if auth.get("ldap") and auth.get("provider", "basic") != "authentik":
        errors.append(
            "auth.ldap requires auth.provider=authentik"
        )

    # authentik: the admin pages are bound to one group, never default-allow
    if auth.get("provider") == "authentik":
        admin_group = str(auth.get("admin_group") or "")
        if not admin_group:
            errors.append("auth.provider=authentik requires auth.admin_group")
        elif not re.fullmatch(r"[A-Za-z0-9._-]+", admin_group):
            errors.append("auth.admin_group may contain only letters, digits, '.', '_' and '-'")

    # authelia_remote: forward-auth against the Authelia of another drayve host
    if auth.get("provider") == "authelia_remote":
        remote = auth.get("remote")
        remote = remote if isinstance(remote, dict) else {}
        forward_url = remote.get("forward_auth_url")
        if not forward_url:
            errors.append(
                "auth.provider=authelia_remote requires auth.remote.forward_auth_url"
            )
        elif not HTTPS_URL_PATTERN.match(str(forward_url)):
            errors.append(
                "auth.remote.forward_auth_url must start with https:// "
                f"(no whitespace or quotes): '{forward_url}'"
            )
        if not remote.get("portal_url"):
            errors.append(
                "auth.provider=authelia_remote requires auth.remote.portal_url"
            )

    # access_control / users / remote: rules shared with the Ansible preflight
    # authentik_remote also checks that the site's Traefik hosts sit below auth.remote.cookie_domain
    # (landing resolves like ansible/vars/drayve_hosts.yml: hosts.landing, services.landing.domain, stack.domain).
    site_hosts = [
        effective_host("traefik"),
        effective_host("grafana"),
        hosts.get("landing") or get_nested(config, "services.landing.domain") or get_nested(config, "stack.domain"),
    ]
    auth_errors, auth_warnings = check_auth(auth, [h for h in site_hosts if h])
    errors.extend(auth_errors)
    warnings.extend(auth_warnings)

    # security.trusted_proxies: same rules as the Ansible preflight
    errors.extend(check_trusted_proxies(config.get("security")))

    # authelia: portal must sit under the session cookie domain
    # (https://www.authelia.com/configuration/session/introduction/)
    if auth.get("provider") == "authelia" and (
        auth.get("cookie_domain") or auth.get("portal_url") or hosts.get("auth")
    ):
        domain = get_nested(config, "stack.domain")
        cookie_domain = auth.get("cookie_domain") or domain
        auth_host = effective_host("auth")
        portal_url = auth.get("portal_url") or (f"https://{auth_host}" if auth_host else None)
        if cookie_domain and portal_url:
            if not str(portal_url).startswith("https://"):
                errors.append(
                    f"auth.portal_url must start with https:// (Authelia requirement): '{portal_url}'"
                )
            else:
                host = urlsplit(str(portal_url)).hostname or ""
                cookie = str(cookie_domain)
                if host != cookie and not host.endswith("." + cookie):
                    errors.append(
                        f"auth.portal_url host '{host}' must equal or be a subdomain of "
                        f"the cookie domain '{cookie}' (auth.cookie_domain)"
                    )

    # authelia: a custom auth.oidc_clients list REPLACES the default list, but
    # Grafana is always rendered with the Authelia OAuth block (login form off).
    # Keep the message core in sync with ansible/tasks/auth_preflight.yml.
    if auth.get("provider") == "authelia" and auth.get("oidc_clients") is not None:
        clients = auth["oidc_clients"]
        monitoring = config.get("monitoring")
        profile = (monitoring.get("profile") if isinstance(monitoring, dict) else None) or "full"
        grafana_on = config.get("monitoring_grafana")
        if grafana_on is None:
            grafana_on = profile == "full"
        has_grafana = isinstance(clients, list) and any(
            isinstance(c, dict) and c.get("id") == "grafana" for c in clients
        )
        if grafana_on and not has_grafana:
            grafana_host = effective_host("grafana", "<domain>")
            errors.append(
                "auth.oidc_clients replaces the default client list and has no client "
                "with id: grafana, but Grafana is deployed with auth.provider=authelia "
                "and signs in only through that client (login form disabled). Add it "
                "to your list, e.g.: {id: grafana, name: Grafana, "
                "authorization_policy: one_factor, consent_mode: implicit, "
                "claims_policy: grafana, "
                f'redirect_uris: ["https://{grafana_host}/login/generic_oauth"], '
                "scopes: [openid, profile, email, groups]}. "
                "See docs/auth-oidc-clients.md"
            )
        elif grafana_on:
            for c in clients:
                if (
                    isinstance(c, dict)
                    and c.get("id") == "grafana"
                    and not c.get("claims_policy")
                ):
                    warnings.append(
                        "auth.oidc_clients defines id: grafana without claims_policy: grafana "
                        "- the ID token then lacks the groups claim and every Grafana admin "
                        "becomes Viewer. Add claims_policy: grafana to the client. "
                        "See docs/auth-oidc-clients.md"
                    )

    # headers.clacks: boolean opt-in
    headers = config.get("headers")
    if headers is not None:
        if not isinstance(headers, dict):
            errors.append("headers must be a mapping")
        elif "clacks" in headers and not isinstance(headers["clacks"], bool):
            errors.append(
                f"headers.clacks must be a boolean (true/false): '{headers['clacks']}'"
            )

    # extra_files: list of {src (required, str), dest? (str), mode? (octal str)}
    extra_files = config.get("extra_files")
    if extra_files is not None:
        if not isinstance(extra_files, list):
            errors.append("extra_files must be a list")
        else:
            for i, entry in enumerate(extra_files):
                where = f"extra_files[{i}]"
                if not isinstance(entry, dict):
                    errors.append(f"{where} must be a mapping with at least 'src'")
                    continue
                src = entry.get("src")
                if not src or not isinstance(src, str):
                    errors.append(f"{where}.src is required and must be a string")
                elif src.startswith("/") or ".." in src.split("/"):
                    errors.append(
                        f"{where}.src must be a relative path under deploy/<host>/ "
                        f"(no leading '/', no '..'): '{src}'"
                    )
                dest = entry.get("dest")
                if dest is not None:
                    if not isinstance(dest, str) or dest.startswith("/") or ".." in dest.split("/"):
                        errors.append(
                            f"{where}.dest must be a relative path "
                            f"(no leading '/', no '..'): '{dest}'"
                        )
                mode = entry.get("mode")
                if mode is not None and not MODE_PATTERN.match(str(mode)):
                    errors.append(
                        f"{where}.mode must be an octal string like '0644': '{mode}'"
                    )

    return errors, warnings


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <stack.yaml>", file=sys.stderr)
        sys.exit(1)

    path = sys.argv[1]
    try:
        with open(path) as f:
            config = yaml.safe_load(f)
    except FileNotFoundError:
        print(f"Error: {path} not found", file=sys.stderr)
        sys.exit(1)
    except yaml.YAMLError as e:
        print(f"Error: Invalid YAML in {path}: {e}", file=sys.stderr)
        sys.exit(1)

    if config is None:
        print(f"Error: {path} is empty", file=sys.stderr)
        sys.exit(1)

    errors, warnings = validate(config)
    if errors:
        print(f"Validation failed for {path}:")
        for err in errors:
            print(f"  - {err}")
        sys.exit(1)

    is_example = "example" in path.lower()
    for warn in warnings:
        if not is_example:
            print(f"  WARNING: {warn}")

    print(f"OK: {path} is valid (drayve_version={config['drayve_version']})")


if __name__ == "__main__":
    main()
