"""Validation of auth.access_control, auth.users, auth.remote and security.trusted_proxies.

One implementation for two callers:

  - scripts/validate-stack.py (``make validate``) imports ``check_auth`` by path.
  - ansible/tasks/auth_preflight.yml uses the filters ``drayve_auth_errors``,
    ``drayve_auth_warnings`` and ``drayve_trusted_proxies_errors`` (Ansible loads this directory automatically because
    it sits next to the playbooks).

Everything here is fail-closed: a value that the Authelia template would turn
into something other than what the operator wrote (a string iterated
character by character, a typo'd group that makes a rule never match, a portal
URL used as forward-auth endpoint) aborts instead.

Messages name the key path. They never echo template syntax from the input and
never see password hashes (those live in secrets.yml).
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

POLICIES = ("deny", "one_factor", "two_factor", "bypass")
USER_KEYS = ("name", "displayname", "email", "groups")
# Keys the Authelia template and the roles actually read. Anything else is
# silently dropped when rendering, so a typo ("resource", "group") would turn a
# narrow rule into a wide one.
ACCESS_CONTROL_KEYS = ("default_policy", "rules")
RULE_KEYS = ("domain", "policy", "groups", "resources", "networks")
REMOTE_KEYS = ("forward_auth_url", "portal_url")
AUTHENTIK_REMOTE_KEYS = ("forward_auth_url", "portal_url", "cookie_domain")
# trusted_proxies: shortest accepted prefix per family (a /1 trusts half the internet)
MIN_PREFIX_V4 = 8
MIN_PREFIX_V6 = 16
IPV4_MAPPED = ipaddress.ip_network("::ffff:0:0/96")
FORWARD_AUTH_PATH = "/api/authz/forward-auth"
AUTHENTIK_FORWARD_AUTH_PATH = "/outpost.goauthentik.io/auth/traefik"
# lower-case DNS name, at least two labels (a bare TLD as cookie domain would span every site)
COOKIE_DOMAIN_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
TEMPLATE_MARKERS = ("{{", "{%")
# Authelia duration: units y M w d h m s, may be chained (e.g. 1h30m)
DURATION_RE = re.compile(r"(?:[0-9]+[yMwdhms])+")
ADDRESS_CHARS = frozenset("0123456789abcdefABCDEF:./")


def _truthy(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return bool(value)


def _is_str_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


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


def _check_policy(value, where, errors) -> None:
    if not isinstance(value, str) or value not in POLICIES:
        errors.append(
            f"{where} must be exactly one of {', '.join(POLICIES)} (lower case), got {value!r}"
        )


def _check_str_list(rule, key, where, errors) -> None:
    if key in rule and not _is_str_list(rule[key]):
        errors.append(
            f"{where}.{key} must be a list of strings (a plain string is an error, "
            f"write [\"...\"]), got {type(rule[key]).__name__}"
        )


def _check_rules(ac, auth, errors, warnings) -> None:
    rules = ac.get("rules")
    if rules is None:
        return
    if not isinstance(rules, list):
        errors.append("auth.access_control.rules must be a list")
        return

    if rules and "default_policy" not in ac:
        errors.append(
            "auth.access_control.default_policy is required as soon as rules are set: "
            "a request that matches no rule falls back to the default, and a silent "
            "one_factor default downgrades every rule that fails to match (typo in a "
            "group, wildcard that does not cover the bare domain). Set it explicitly, "
            "deny is the recommended value."
        )

    for i, rule in enumerate(rules):
        where = f"auth.access_control.rules[{i}]"
        if not isinstance(rule, dict):
            errors.append(f"{where} must be a mapping")
            continue

        _check_keys(rule, RULE_KEYS, where, errors)

        domains = None
        if "domain" not in rule:
            errors.append(f"{where}.domain is required")
        else:
            d = rule["domain"]
            if isinstance(d, str):
                domains = [d]
            elif _is_str_list(d) and d:
                domains = d
            else:
                errors.append(f"{where}.domain must be a string or a non-empty list of strings")
            _check_template_syntax(d, f"{where}.domain", errors)

        if "policy" not in rule:
            errors.append(f"{where}.policy is required")
        else:
            _check_policy(rule["policy"], f"{where}.policy", errors)

        for key in ("groups", "resources", "networks"):
            _check_str_list(rule, key, where, errors)
            if key in rule:
                _check_template_syntax(rule[key], f"{where}.{key}", errors)

        _rule_warnings(rule, where, domains, warnings)


def _rule_warnings(rule, where, domains, warnings) -> None:
    bypass = rule.get("policy") == "bypass"
    groups = rule.get("groups") if _is_str_list(rule.get("groups")) else []
    resources = rule.get("resources") if _is_str_list(rule.get("resources")) else []
    names = {d.lower() for d in domains or []}

    wildcards = [d for d in names if d.startswith("*.")]
    if bypass and not groups and not resources and wildcards:
        warnings.append(
            f"{where}: bypass on a wildcard domain ({', '.join(sorted(wildcards))}) without "
            "groups or resources opens every host below it without login"
        )
    for w in sorted(wildcards):
        if w[2:] not in names:
            warnings.append(
                f"{where}.domain: '{w}' does not cover '{w[2:]}' itself; add '{w[2:]}' to "
                "the same rule if the bare domain is meant to be covered"
            )
    if bypass:
        for res in resources:
            if not res.startswith("^"):
                warnings.append(
                    f"{where}.resources: bypass regex is not anchored with '^' and also "
                    "matches that text later in the path or query (e.g. '^/public/' "
                    "instead of '/public')"
                )
                break


def _check_users(auth, errors) -> list | None:
    users = auth.get("users")
    if users is None:
        return None
    if not isinstance(users, list):
        errors.append("auth.users must be a list")
        return None
    seen: dict[str, str] = {}
    for i, user in enumerate(users):
        where = f"auth.users[{i}]"
        if not isinstance(user, dict):
            errors.append(f"{where} must be a mapping")
            continue
        for key in user:
            if key not in USER_KEYS:
                errors.append(
                    f"{where}.{key} is not supported (allowed: {', '.join(USER_KEYS)}); "
                    "to lock a user out, remove the entry from auth.users "
                    "(there is no 'disabled' switch)"
                )
        name = user.get("name")
        if not isinstance(name, str) or not name:
            errors.append(f"{where}.name must be a non-empty string")
        else:
            _check_template_syntax(name, f"{where}.name", errors)
            folded = name.lower()
            if folded in seen:
                errors.append(
                    f"{where}.name '{name}' duplicates '{seen[folded]}' (user names must "
                    "be unique ignoring case)"
                )
            else:
                seen[folded] = name
        if "groups" in user:
            if not _is_str_list(user["groups"]):
                errors.append(f"{where}.groups must be a list of strings")
            else:
                _check_template_syntax(user["groups"], f"{where}.groups", errors)
    return users


def _check_group_existence(ac, users, errors) -> None:
    rules = ac.get("rules")
    if not isinstance(rules, list):
        return
    known = set()
    for u in users or []:
        if isinstance(u, dict) and _is_str_list(u.get("groups")):
            known.update(u["groups"])
    folded = {}
    for g in known:
        folded.setdefault(g.lower(), g)
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict) or not _is_str_list(rule.get("groups")):
            continue
        for g in rule["groups"]:
            if _has_template(g) or g in known:
                continue
            msg = (
                f"auth.access_control.rules[{i}].groups: group '{g}' is not a group of any "
                "entry in auth.users (file backend, case-sensitive), so this rule can "
                "never match"
            )
            if g.lower() in folded:
                msg += f"; did you mean '{folded[g.lower()]}'? (group names differ in case)"
            errors.append(msg)


def _check_remote(auth, errors, warnings) -> None:
    remote = auth.get("remote")
    remote = remote if isinstance(remote, dict) else {}
    _check_keys(remote, REMOTE_KEYS, "auth.remote", errors)
    fwd = remote.get("forward_auth_url")
    portal = remote.get("portal_url")

    fwd_host = None
    if fwd and isinstance(fwd, str) and fwd.startswith("https://"):
        parts = urlsplit(fwd)
        fwd_host = parts.hostname
        if parts.path != FORWARD_AUTH_PATH:
            errors.append(
                "auth.remote.forward_auth_url must point at the Authelia forward-auth "
                f"endpoint with the path {FORWARD_AUTH_PATH} (got path {parts.path or '/'!r}); "
                "the portal root or /api/health answers 200 to everyone and would let "
                "all requests through"
            )

    if portal:
        if not isinstance(portal, str) or not portal.startswith("https://"):
            errors.append(f"auth.remote.portal_url must start with https://: {portal!r}")
        elif fwd_host:
            p_host = urlsplit(portal).hostname or ""
            labels = p_host.split(".")
            parent = ".".join(labels[1:]) if len(labels) > 2 else p_host
            if not (
                fwd_host == p_host
                or fwd_host.endswith("." + p_host)
                or fwd_host.endswith("." + parent)
            ):
                warnings.append(
                    f"auth.remote.forward_auth_url host '{fwd_host}' is not below the host "
                    f"or domain of auth.remote.portal_url ('{p_host}'); check that this "
                    "really is the Authelia of the portal"
                )


def _is_duration(value) -> bool:
    return isinstance(value, str) and DURATION_RE.fullmatch(value) is not None


def _check_session(auth, errors) -> None:
    """auth.session_*: Authelia duration strings; remember_me may also be the integer -1."""
    for key in ("session_inactivity", "session_expiration", "session_remember_me"):
        value = auth.get(key)
        if value is None:
            continue
        if _is_duration(value):
            continue
        where = f"auth.{key}"
        if key == "session_remember_me":
            if isinstance(value, int) and not isinstance(value, bool) and value == -1:
                continue
            hint = ""
            if value == "-1":
                hint = (
                    " (the string \"-1\" makes Authelia refuse to start or leaves remember-me on; "
                    "write -1 as an unquoted number to switch remember-me off)"
                )
            errors.append(
                f"{where} must be a duration string like 30m, 8h, 1d or the unquoted integer -1 "
                f"(off), got {value!r}{hint}"
            )
        else:
            errors.append(f"{where} must be a duration string like 30m, 8h or 1d, got {value!r}")


def _below(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _check_authentik_remote(auth, hosts, errors, warnings) -> None:
    """authentik_remote: forwardAuth against a central Authentik (proxy provider, domain mode)."""
    remote = auth.get("remote")
    remote = remote if isinstance(remote, dict) else {}
    _check_keys(remote, AUTHENTIK_REMOTE_KEYS, "auth.remote", errors)
    fwd = remote.get("forward_auth_url")
    cookie = remote.get("cookie_domain")
    portal = remote.get("portal_url")

    fwd_host = None
    if not fwd:
        errors.append(
            "auth.provider=authentik_remote requires auth.remote.forward_auth_url "
            f"(https://<authentik host>{AUTHENTIK_FORWARD_AUTH_PATH})"
        )
    elif (
        not isinstance(fwd, str)
        or not fwd.startswith("https://")
        or any(c.isspace() or c in "\"'" for c in fwd)
    ):
        errors.append(
            "auth.remote.forward_auth_url must be a string starting with https:// "
            "(no whitespace or quotes)"
        )
    elif _has_template(fwd):
        _check_template_syntax(fwd, "auth.remote.forward_auth_url", errors)
    else:
        parts = urlsplit(fwd)
        fwd_host = parts.hostname
        if parts.path != AUTHENTIK_FORWARD_AUTH_PATH:
            errors.append(
                "auth.remote.forward_auth_url must point at the Authentik forward-auth "
                f"endpoint with the path {AUTHENTIK_FORWARD_AUTH_PATH} (got path "
                f"{parts.path or '/'!r}); any other path does not run the proxy provider's "
                "authorisation check"
            )
        if parts.query or parts.fragment:
            errors.append("auth.remote.forward_auth_url must not carry a query or fragment")

    cookie_ok = False
    if cookie is None or cookie == "":
        errors.append(
            "auth.provider=authentik_remote requires auth.remote.cookie_domain (the 'Cookie "
            "domain' of the Authentik proxy provider, e.g. example.org)"
        )
    elif not isinstance(cookie, str) or not COOKIE_DOMAIN_RE.fullmatch(cookie):
        shown = "" if not isinstance(cookie, str) or _has_template(cookie) else f" (got {cookie!r})"
        errors.append(
            "auth.remote.cookie_domain must be a lower-case domain with at least two labels, "
            "without scheme, port, path or leading dot, e.g. example.org" + shown
        )
    else:
        cookie_ok = True

    if portal and (
        not isinstance(portal, str)
        or not portal.startswith("https://")
        or any(c.isspace() or c in "\"'" for c in portal)
    ):
        errors.append("auth.remote.portal_url must be a string starting with https://")

    if not cookie_ok:
        return
    if fwd_host and not _below(fwd_host, cookie):
        warnings.append(
            f"auth.remote.forward_auth_url host '{fwd_host}' is not below auth.remote."
            f"cookie_domain '{cookie}'; the Authentik login sets the cookie for that domain "
            "and the browser rejects it from a host outside it"
        )
    for host in hosts or []:
        if not isinstance(host, str) or not host:
            continue
        if _has_template(host) or not _below(host.lower(), cookie):
            shown = "a host" if _has_template(host) else f"host '{host}'"
            errors.append(
                f"{shown} of this site is not equal to or below auth.remote.cookie_domain "
                f"'{cookie}': the Authentik cookie is not valid there and every request "
                "would loop through the login"
            )


def check_auth(auth, hosts=None) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for the ``auth`` section of a stack.

    ``hosts``: FQDNs of this site's Traefik hosts (checked against
    ``auth.remote.cookie_domain`` with authentik_remote); optional.
    """
    errors: list[str] = []
    warnings: list[str] = []
    if auth is None:
        return errors, warnings
    if not isinstance(auth, dict):
        errors.append(f"auth must be a mapping, got {type(auth).__name__}")
        return errors, warnings
    provider = auth.get("provider", "basic")

    if provider == "authelia_remote":
        _check_remote(auth, errors, warnings)

    if provider == "authentik_remote":
        _check_authentik_remote(auth, hosts, errors, warnings)

    if provider == "authelia":
        _check_session(auth, errors)
        ac = auth.get("access_control")
        users = _check_users(auth, errors)
        if ac is not None:
            if not isinstance(ac, dict):
                errors.append("auth.access_control must be a mapping")
            else:
                _check_keys(ac, ACCESS_CONTROL_KEYS, "auth.access_control", errors)
                if "default_policy" in ac:
                    _check_policy(ac["default_policy"], "auth.access_control.default_policy", errors)
                _check_rules(ac, auth, errors, warnings)
                if not _truthy(auth.get("lldap", False)):
                    _check_group_existence(ac, users, errors)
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


def drayve_auth_errors(auth, hosts=None):
    return check_auth(auth, hosts)[0]


def drayve_auth_warnings(auth, hosts=None):
    return check_auth(auth, hosts)[1]


def drayve_trusted_proxies_errors(security):
    return check_trusted_proxies(security)


class FilterModule:
    def filters(self):
        return {
            "drayve_auth_errors": drayve_auth_errors,
            "drayve_auth_warnings": drayve_auth_warnings,
            "drayve_trusted_proxies_errors": drayve_trusted_proxies_errors,
        }
