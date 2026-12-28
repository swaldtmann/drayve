"""Validation of auth.provider, auth.remote (authentik_remote), auth.ldap.password_writeback and security.trusted_proxies.

One implementation for two callers:

  - scripts/validate-stack.py (``make validate``) imports ``check_auth`` by path.
  - ansible/tasks/auth_preflight.yml uses the filters ``drayve_auth_errors``,
    ``drayve_auth_warnings`` and ``drayve_trusted_proxies_errors`` (Ansible loads this directory automatically because
    it sits next to the playbooks).

Everything here is fail-closed: a value that a template would turn into
something other than what the operator wrote aborts instead.

Messages name the key path. They never echo template syntax from the input and
never see password hashes (those live in secrets.yml).
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

REMOVED_PROVIDERS = ("authelia", "authelia_remote")
AUTHENTIK_REMOTE_KEYS = ("authentik_url", "portal_url")
# domain-mode keys of the unreleased first authentik_remote design: replaced by authentik_url
AUTHENTIK_REMOTE_REMOVED_KEYS = ("forward_auth_url", "cookie_domain")
# trusted_proxies: shortest accepted prefix per family (a /1 trusts half the internet)
MIN_PREFIX_V4 = 8
MIN_PREFIX_V6 = 16
IPV4_MAPPED = ipaddress.ip_network("::ffff:0:0/96")
TEMPLATE_MARKERS = ("{{", "{%")
ADDRESS_CHARS = frozenset("0123456789abcdefABCDEF:./")


def _has_template(value: str) -> bool:
    return any(marker in value for marker in TEMPLATE_MARKERS)


def _check_template_syntax(value, where, errors) -> None:
    """Reject Jinja markers; never echo the offending value."""
    strings = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    if any(isinstance(s, str) and _has_template(s) for s in strings):
        errors.append(
            f"{where} contains template syntax ('{{{{' or '{{%'), which is not allowed "
            "in this key"
        )


def _check_keys(mapping, allowed, where, errors) -> None:
    for key in mapping:
        if key not in allowed:
            errors.append(
                f"{where}.{key} is not supported (allowed: {', '.join(allowed)}); a misspelled "
                "key is ignored when rendering and would change what the rule matches"
            )


def _check_authentik_remote(auth, errors) -> None:
    """authentik_remote: own proxy outpost on the site, connected to a central Authentik."""
    remote = auth.get("remote")
    remote = remote if isinstance(remote, dict) else {}
    for key in AUTHENTIK_REMOTE_REMOVED_KEYS:
        if key in remote:
            errors.append(
                f"auth.remote.{key} is no longer supported with authentik_remote: the site runs "
                "its own Authentik outpost and needs only auth.remote.authentik_url "
                "(the https:// origin of the central Authentik)"
            )
    _check_keys(
        {k: v for k, v in remote.items() if k not in AUTHENTIK_REMOTE_REMOVED_KEYS},
        AUTHENTIK_REMOTE_KEYS,
        "auth.remote",
        errors,
    )
    url = remote.get("authentik_url")
    portal = remote.get("portal_url")

    if not url:
        errors.append(
            "auth.provider=authentik_remote requires auth.remote.authentik_url "
            "(https://<central Authentik host>)"
        )
    elif (
        not isinstance(url, str)
        or not url.startswith("https://")
        or any(c.isspace() or c in "\"'" for c in url)
    ):
        errors.append(
            "auth.remote.authentik_url must be a string starting with https:// "
            "(no whitespace or quotes)"
        )
    elif _has_template(url):
        _check_template_syntax(url, "auth.remote.authentik_url", errors)
    else:
        parts = urlsplit(url)
        if not parts.hostname or parts.path not in ("", "/") or parts.query or parts.fragment:
            errors.append(
                "auth.remote.authentik_url must be the https:// origin of the central Authentik "
                "(host and optional port, no path, query or fragment)"
            )

    if portal and (
        not isinstance(portal, str)
        or not portal.startswith("https://")
        or any(c.isspace() or c in "\"'" for c in portal)
    ):
        errors.append("auth.remote.portal_url must be a string starting with https://")


def check_auth(auth) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for the ``auth`` section of a stack."""
    errors: list[str] = []
    warnings: list[str] = []
    if auth is None:
        return errors, warnings
    if not isinstance(auth, dict):
        errors.append(f"auth must be a mapping, got {type(auth).__name__}")
        return errors, warnings
    provider = auth.get("provider", "basic")

    if provider in REMOVED_PROVIDERS:
        errors.append(
            f"auth.provider={provider} was removed (Authelia is no longer supported); "
            "switch to auth.provider=authentik (own Authentik) or authentik_remote "
            "(central Authentik) - see CHANGELOG"
        )

    if provider == "authentik_remote":
        _check_authentik_remote(auth, errors)

    ldap = auth.get("ldap")
    if isinstance(ldap, dict) and "password_writeback" in ldap and not isinstance(ldap["password_writeback"], bool):
        errors.append(
            "auth.ldap.password_writeback must be a boolean (true/false), "
            f"got {type(ldap['password_writeback']).__name__}"
        )
    return errors, warnings


def check_trusted_proxies(security) -> list[str]:
    """Return errors for ``security.trusted_proxies`` (extra Traefik trustedIPs).

    The entries are written into the Traefik static config next to the Docker
    range, so each one must be a plain address or network. Anything that would
    trust (almost) the whole internet (prefix length 0, IPv4 shorter than /8, IPv6
    shorter than /16, anything in the IPv4-mapped range ::ffff:0:0/96, which Go's
    checker applies to every IPv4 address) or that is not unambiguous (host bits
    set, netmask notation, zone id, whitespace) aborts. Values are never
    echoed: they may carry template syntax.
    """
    if security is None:
        return []
    if not isinstance(security, dict):
        return [f"security must be a mapping, got {type(security).__name__}"]
    if "trusted_proxies" not in security:
        return []
    where = "security.trusted_proxies"
    entries = security["trusted_proxies"]
    if not isinstance(entries, list):
        return [
            f"{where} must be a list of IP addresses or networks (a plain string is an "
            f"error, write [\"203.0.113.10/32\"]), got {type(entries).__name__}"
        ]
    errors: list[str] = []
    for i, entry in enumerate(entries):
        item = f"{where}[{i}]"
        if not isinstance(entry, str) or not entry:
            errors.append(f"{item} must be a non-empty string")
            continue
        prefix = entry.partition("/")[2]
        if not set(entry) <= ADDRESS_CHARS or ("/" in entry and not prefix.isdigit()):
            errors.append(
                f"{item} is not a plain IPv4/IPv6 address or CIDR network (no spaces, quotes, "
                "zone ids or netmask notation)"
            )
            continue
        try:
            network = ipaddress.ip_network(entry, strict=True)
        except ValueError:
            errors.append(
                f"{item} is not a valid IP address or CIDR network (network address with "
                "no host bits set, e.g. 203.0.113.10/32 or 198.51.100.0/24)"
            )
            continue
        if network.prefixlen == 0:
            errors.append(
                f"{item} has prefix length 0 and would trust every client address; list "
                "the addresses of the proxies in front of Traefik, e.g. 203.0.113.10/32"
            )
        elif network.version == 4 and network.prefixlen < MIN_PREFIX_V4:
            errors.append(
                f"{item} has a prefix shorter than /{MIN_PREFIX_V4} and would trust a large "
                "part of the IPv4 internet; list the addresses of the proxies in front of "
                "Traefik, e.g. 203.0.113.10/32"
            )
        elif network.version == 6 and network.prefixlen < MIN_PREFIX_V6:
            errors.append(
                f"{item} has a prefix shorter than /{MIN_PREFIX_V6} and would trust a large "
                "part of the IPv6 internet; list the addresses of the proxies in front of "
                "Traefik, e.g. 2001:db8::1/128"
            )
        elif network.version == 6 and network.overlaps(IPV4_MAPPED):
            errors.append(
                f"{item} is an IPv4-mapped IPv6 network (::ffff:0:0/96 or inside it); Traefik "
                "applies it to the matching IPv4 clients and /96 covers all of them. Write the "
                "entry as IPv4, e.g. 203.0.113.10/32"
            )
    return errors


# ---- Ansible filter plugin ---------------------------------------------------------


def drayve_auth_errors(auth):
    return check_auth(auth)[0]


def drayve_auth_warnings(auth):
    return check_auth(auth)[1]


def drayve_trusted_proxies_errors(security):
    return check_trusted_proxies(security)


class FilterModule:
    def filters(self):
        return {
            "drayve_auth_errors": drayve_auth_errors,
            "drayve_auth_warnings": drayve_auth_warnings,
            "drayve_trusted_proxies_errors": drayve_trusted_proxies_errors,
        }
