#!/usr/bin/env python3
"""Validate a stack.yaml against the Drayve schema."""

import importlib.util
import sys
import yaml
import re
from pathlib import Path

SCHEMA_PATH = "config/stack.schema.yaml"

ENUMS = {
    "drayve_version": ["0.1.0"],
    "provider.type": ["hetzner", "manual"],
    "auth.provider": ["none", "basic", "authentik", "authentik_remote"],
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
# auth.branding: file names end up as authentik media paths (authentik allows [a-zA-Z0-9._/-], no '..', no leading '.')
BRANDING_PATH_PATTERN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]*$")
BRANDING_KEYS = ("dir", "title", "flow_title", "logo", "favicon", "css", "theme", "app_icons")
BRANDING_FILE_KEYS = ("logo", "favicon", "css")
BRANDING_THEMES = ("light", "dark", "automatic")
APP_SLUG_PATTERN = re.compile(r"^[-a-zA-Z0-9_]+$")
# Monitoring centre / log sender (flat monitoring_* keys, same rules as the monitoring role asserts)
INGEST_ENTRYPOINT_PATTERN = re.compile(r"^[a-z0-9-]+(,[a-z0-9-]+)*$")
WAL_AGE_PATTERN = re.compile(r"^([0-9]+(s|m|h))?$")
# Loki rejects samples older than reject_old_samples_max_age (upstream default 168h; drayve does not
# set it). A longer WAL age would make Alloy buffer lines Loki then answers with 400 -> dropped, silently.
LOKI_REJECT_OLD_SAMPLES_MAX_AGE_SECONDS = 168 * 3600
RETENTION_PATTERN = re.compile(r"^[0-9]+(h|d|w)$")
EXTRA_HOST_PATTERN = re.compile(
    r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?:([0-9]{1,3}(\.[0-9]{1,3}){3}|[0-9a-f:]*:[0-9a-f:]*)$"
)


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


def _branding_path_ok(value):
    return (
        isinstance(value, str)
        and bool(BRANDING_PATH_PATTERN.match(value))
        and ".." not in value.split("/")
        and "//" not in value
    )


def check_branding(branding, provider):
    """Return errors for ``auth.branding`` (see the schema; opt-in, authentik only)."""
    errors = []
    if provider != "authentik":
        errors.append("auth.branding requires auth.provider=authentik")
    if not isinstance(branding, dict):
        return errors + ["auth.branding must be a mapping"]
    for key in branding:
        if key not in BRANDING_KEYS:
            errors.append(f"auth.branding.{key}: unknown key (allowed: {', '.join(BRANDING_KEYS)})")
    if not branding.get("dir"):
        errors.append("auth.branding.dir is required (directory of the files, relative to the consumer repo)")
    elif not _branding_path_ok(branding["dir"]):
        errors.append(
            "auth.branding.dir must be a relative path (letters, digits, '.', '_', '-', '/'; "
            f"no leading '/', no '..'): '{branding['dir']}'"
        )
    for key in ("title", "flow_title"):
        if key in branding and (not isinstance(branding[key], str) or not branding[key].strip()):
            errors.append(f"auth.branding.{key} must be a non-empty string")
    for key in BRANDING_FILE_KEYS:
        if key in branding and not _branding_path_ok(branding[key]):
            errors.append(
                f"auth.branding.{key} must be a file path below auth.branding.dir (letters, digits, "
                f"'.', '_', '-', '/'; no leading '/', no '..'): '{branding[key]}'"
            )
    if "theme" in branding and branding["theme"] not in BRANDING_THEMES:
        errors.append(f"auth.branding.theme must be one of {list(BRANDING_THEMES)}: '{branding['theme']}'")
    icons = branding.get("app_icons")
    if icons is not None:
        if not isinstance(icons, dict):
            errors.append("auth.branding.app_icons must be a mapping of application slug -> icon file")
        else:
            for slug, icon in icons.items():
                if not isinstance(slug, str) or not APP_SLUG_PATTERN.match(slug):
                    errors.append(f"auth.branding.app_icons: invalid application slug '{slug}'")
                if not _branding_path_ok(icon):
                    errors.append(
                        f"auth.branding.app_icons.{slug} must be a file path below auth.branding.dir "
                        f"(no leading '/', no '..'): '{icon}'"
                    )
    return errors


def _ip_or_cidr_ok(value):
    import ipaddress

    if not isinstance(value, str):
        return False
    try:
        ipaddress.ip_network(value, strict=False)
    except ValueError:
        return False
    return True


def _extra_host_ok(value):
    import ipaddress

    if not isinstance(value, str) or not EXTRA_HOST_PATTERN.match(value):
        return False
    try:
        ipaddress.ip_address(value.split(":", 1)[1])
    except ValueError:
        return False
    return True


def check_monitoring_centre(config):
    """Rules for the Loki ingest (centre), the Alloy WAL and retention (sender / centre)."""
    errors = []
    mon = config.get("monitoring")
    mon = mon if isinstance(mon, dict) else {}

    if "monitoring_loki_wal_max_age" in config:
        age = config["monitoring_loki_wal_max_age"]
        if not isinstance(age, str) or not WAL_AGE_PATTERN.match(age):
            errors.append(
                f"Invalid monitoring_loki_wal_max_age: '{age}' (empty or a duration like 30m / 48h)"
            )
        elif age:
            seconds = int(age[:-1]) * {"s": 1, "m": 60, "h": 3600}[age[-1]]
            if seconds > LOKI_REJECT_OLD_SAMPLES_MAX_AGE_SECONDS:
                errors.append(
                    f"monitoring_loki_wal_max_age: '{age}' is longer than Loki's "
                    "reject_old_samples_max_age (168h): Loki answers 400 for older lines and "
                    "Alloy drops them without retry (use 168h or less)"
                )

    if "monitoring_log_mask_ips" in config and not isinstance(config["monitoring_log_mask_ips"], bool):
        errors.append(
            f"monitoring_log_mask_ips must be a boolean (true/false): '{config['monitoring_log_mask_ips']}'"
        )

    if "monitoring_loki_retention_period" in config:
        period = config["monitoring_loki_retention_period"]
        if not isinstance(period, str) or not RETENTION_PATTERN.match(period):
            errors.append(
                f"Invalid monitoring_loki_retention_period: '{period}' (a duration like 336h, 14d or 2w)"
            )

    if "monitoring_alloy_extra_hosts" in config:
        hosts = config["monitoring_alloy_extra_hosts"]
        if not isinstance(hosts, list) or not all(_extra_host_ok(h) for h in hosts):
            errors.append(
                f"Invalid monitoring_alloy_extra_hosts: {hosts!r} (a list of 'name:IP' strings)"
            )

    if "monitoring_loki_ingest_enabled" in config:
        enabled = config["monitoring_loki_ingest_enabled"]
        if not isinstance(enabled, bool):
            errors.append(
                f"monitoring_loki_ingest_enabled must be a boolean (true/false): '{enabled}'"
            )
            return errors
    else:
        enabled = False

    if "monitoring_loki_ingest_entrypoint" in config:
        ep = config["monitoring_loki_ingest_entrypoint"]
        if not isinstance(ep, str) or not INGEST_ENTRYPOINT_PATTERN.match(ep):
            errors.append(
                f"Invalid monitoring_loki_ingest_entrypoint: '{ep}' (entrypoint names, comma-separated)"
            )

    if "monitoring_loki_ingest_allowlist" in config:
        allow = config["monitoring_loki_ingest_allowlist"]
        if not isinstance(allow, list) or not all(_ip_or_cidr_ok(a) for a in allow):
            errors.append(
                f"Invalid monitoring_loki_ingest_allowlist: {allow!r} (a list of IPs / CIDRs)"
            )

    host = config.get("monitoring_loki_ingest_host")
    if enabled or host not in (None, ""):
        if not isinstance(host, str) or not HOSTNAME_PATTERN.match(host):
            errors.append(
                f"Invalid or missing monitoring_loki_ingest_host: '{host or ''}' "
                "(lowercase FQDN, required when monitoring_loki_ingest_enabled is true)"
            )
            host = None

    if enabled:
        # needs a local Loki: profile full (unless monitoring.loki=false) or monitoring.loki=true
        loki_local = mon.get("loki") if "loki" in mon else mon.get("profile", "none") == "full"
        if not loki_local:
            errors.append(
                "monitoring_loki_ingest_enabled needs a local Loki "
                "(monitoring.profile: full, or monitoring.loki: true)"
            )
        if host:
            stack = config.get("stack") if isinstance(config.get("stack"), dict) else {}
            domain = str(stack.get("domain") or "")
            svc_hosts = config.get("hosts") if isinstance(config.get("hosts"), dict) else {}
            if domain:
                builtin = {k: (svc_hosts.get(k) or (domain if k == "landing" else f"{k}.{domain}"))
                           for k in HOST_KEYS}
                clash = [k for k, v in builtin.items() if v == host]
                if clash:
                    errors.append(
                        f"monitoring_loki_ingest_host '{host}' collides with the built-in "
                        f"{clash[0]} host (use its own name)"
                    )
    return errors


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

    # lldap only with authentik (LDAP source)
    auth = config.get("auth", {})
    if auth is None:
        auth = {}
    elif not isinstance(auth, dict):
        errors.extend(check_auth(auth)[0])
        auth = {}
    if auth.get("lldap") and auth.get("provider", "basic") != "authentik":
        errors.append(
            "auth.lldap=true requires auth.provider=authentik"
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

    # auth.branding: optional, own blueprint (authentik only)
    if "branding" in auth:
        errors.extend(check_branding(auth["branding"], auth.get("provider", "basic")))

    # auth.provider / remote: rules shared with the Ansible preflight
    auth_errors, auth_warnings = check_auth(auth)
    errors.extend(auth_errors)
    warnings.extend(auth_warnings)

    # monitoring centre / log sender
    errors.extend(check_monitoring_centre(config))

    # security.trusted_proxies: same rules as the Ansible preflight
    errors.extend(check_trusted_proxies(config.get("security")))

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
