# Configuration Reference

All Drayve configuration lives in a single `stack.yaml` at the repository root. The full schema is defined in `config/stack.schema.yaml`.

## Minimal example

```yaml
drayve_version: "0.1.0"
stack:
  name: myserver
  domain: example.com
```

Everything else has sensible defaults. This gives you: basic auth, full monitoring, CrowdSec, quickstart secrets, no backup.

## Sections

### `stack` (required)

| Key | Type | Description |
|-----|------|-------------|
| `name` | string | Server name. Used for inventory, hcloud, DNS. Pattern: `^[a-z][a-z0-9-]*$` |
| `domain` | string | Primary domain. Services are exposed as subdomains (`grafana.<domain>`, `traefik.<domain>`, etc.); override single names with [`hosts`](#hosts-optional) |
| `acme_email` | string | Email for Let's Encrypt certificate notifications. Required for TLS. |

### `hosts` (optional)

Hostnames of the built-in services. Each defaults to `<service>.<stack.domain>`, so a stack without this block behaves exactly as before.

| Key | Default | Service |
|-----|---------|---------|
| `auth` | `auth.<stack.domain>` | Authentik portal |
| `grafana` | `grafana.<stack.domain>` | Grafana |
| `traefik` | `traefik.<stack.domain>` | Traefik dashboard |
| `ldap` | `ldap.<stack.domain>` | LLDAP web UI |
| `landing` | `<stack.domain>` (or `services.landing.domain` if set) | Landing page |

Values are lowercase FQDNs: no scheme, port or path. An empty value counts as unset. `make validate` rejects anything else, and unknown keys.

```yaml
stack:
  domain: lancre.example.de
hosts:
  auth: auth.example.org   # everything else stays <service>.lancre.example.de
```

All templates and scripts read one derived variable, `drayve_hosts.<service>` (defined in `ansible/vars/drayve_hosts.yml`, loaded by `vars_files` in each play that needs it). `tests/python/test_service_hosts.py` fails if a `<service>.{{ drayve_domain }}` is hard-wired again.

**A host outside `*.<stack.domain>` needs more than the override:**

- **DNS:** create the record yourself (A/AAAA to this host). Drayve only writes DNS for the host it provisions.
- **Certificate:** Traefik requests one certificate per router host, with no wildcard. With the default `acme_challenge: http` (HTTP-01) any name that resolves to this host works. With `acme_challenge: dns` the DNS provider token must manage the zone of that name, otherwise issuance fails.
- **Authentik:** proxy providers run in `forward_single` mode (one cookie per app host), which does not need a shared cookie domain. The embedded outpost's `authentik_host` and the Grafana OIDC redirect URI follow `hosts.auth` / `hosts.grafana` on the next bootstrap. The outpost router matches `*.<stack.domain>` plus, when they sit elsewhere, `hosts.traefik` and `hosts.landing`. Apps you add under other domains need their own outpost route in their compose override.
- **Authentik admin MFA:** the bootstrap enforces a second factor for admins only (superusers and members of `auth.admin_group`). An admin without a device is sent to a TOTP setup at the next password login; an admin with a device is asked by the default MFA stage as before; other users log in as before. It uses own objects (`drayve-admin-mfa-*`, policy `drayve-admin-without-mfa-device`) bound to `default-authentication-flow` after the default MFA stage, because the default flow and its stages are blueprint-managed and reset on authentik updates. API tokens (bootstrap) are not affected. Remove the stage binding in the admin UI to opt out; the next bootstrap run re-creates it.
- **Not covered:** the `whoami` proxy provider that the Authentik bootstrap creates is still `whoami.<stack.domain>`. Compose overrides and `apps[]` entries name their own hosts.

### `provider`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `type` | string | `hetzner` | `hetzner` — auto-provision via hcloud CLI. `manual` — use an existing server |
| `server_type` | string | `cx23` | Hetzner server type (hetzner only) |
| `location` | string | `fsn1` | Hetzner datacenter (hetzner only) |
| `hcloud_ssh_key` | string | — | Name of the SSH key in hcloud. **Required** for `type: hetzner` — provision fails without it |
| `hcloud_dns_context` | string | — | hcloud CLI context for DNS API. Used by `make burn` for DNS cleanup. If empty, DNS records must be removed manually |

### `auth`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `provider` | string | `basic` | `none` — no auth. `basic` — HTTP basic auth. `authentik` — enterprise SSO. `authentik_remote` — no Authentik on this host, own proxy outpost against a central Authentik on another host (see below) |
| `lldap` | bool | `false` | Deploy LLDAP as user backend (authentik only) |
| `lldap_base_dn` | string | `DC=drayve,DC=local` | LDAP base DN (authentik + lldap only) |
| `ldap` | object | — | Authentik only: LDAP source. Keys: `host`, `port` (636 = LDAPS), `base_dn`, `bind_dn`, `start_tls`, `readonly`, `sync_interval`, `password_writeback` (default `false`, see [LDAP password writeback](#ldap-password-writeback-authldappassword_writeback)); layout (defaults for 389-DS): `user_dn` (`ou=people`), `group_dn` (`ou=groups`), `user_filter`, `group_filter`, `uniqueness_field` (`entryUUID`), `group_membership_field` (`member`), `user_mappings`, `group_name_attr` (`cn`), `tls_ca_name` (name of a CA keypair in Authentik; empty = server certificate not verified). The bind password comes from `ldap_bind_password` in `secrets.yml` |
| `branding` | object | — | Authentik only: optional branding, see [Authentik branding](#authentik-branding-authbranding). Keys: `dir` (required), `title`, `flow_title`, `logo`, `favicon`, `css`, `theme`, `app_icons` |
| `remote.portal_url` | string | — | Portal URL of the central Authentik, `https://` only; used for the landing-page link (optional; without it the landing page shows no auth card) |
| `remote.authentik_url` | string | — | `authentik_remote` only, **required**: `https://` origin of the central Authentik (host and optional port, no path), e.g. `https://auth.authbox.org`. The site's `authentik-outpost` container connects there. The keys `forward_auth_url` and `cookie_domain` of the first `authentik_remote` design are refused |

#### LDAP password writeback (`auth.ldap.password_writeback`)

Boolean, default `false`. With `true`, a password that is changed or reset in Authentik is also written to the LDAP server (`sync_users_password` of the LDAP source `drayve-ldap`).

- The bind account (`bind_dn`) needs write access to `userPassword` of the user entries. drayve does not set this up; grant it on the LDAP server first. If the LDAP server refuses the write, Authentik refuses the password change.
- With `false`, the old LDAP password stays valid after a password change in Authentik: services that log in against LDAP directly still accept it, and so does Authentik. drayve sets `password_login_update_internal_password` on the source, so a login with the old password succeeds through an LDAP bind and is then stored in Authentik again.
- Every deploy writes the configured value to the LDAP source. A switch set by hand in the Authentik admin UI is lost with the next deploy; set it here.
- The key `readonly` has no influence on this.

#### Authentik branding (`auth.branding`)

Optional (`auth.provider: authentik` only). Without the block nothing changes: no blueprint, no files, no compose mount, no extra API call.

```yaml
auth:
  provider: authentik
  admin_group: lancre-admins
  branding:
    dir: branding/authentik            # relative to the consumer repo root; must exist, no leading "/" or ".."
    title: "SW MiT - Anmeldung"        # brand title (browser tab)
    flow_title: "Anmeldung"            # title of default-authentication-flow (stock: "Welcome to authentik!")
    logo: logo.svg                     # files below dir (letters, digits, . _ - /)
    favicon: favicon.svg
    css: custom.css                    # embedded into the brand (Custom CSS)
    theme: light                       # light | dark | automatic; fixed UI theme (default: follows the browser)
    app_icons:                         # application slug -> icon file
      grafana: app-icons/grafana.svg
      landing: app-icons/landing.svg
```

All keys but `dir` are optional; only what is set is written. How it works (authentik 2026.8):

- The role renders **one own blueprint**, `<deploy_dir>/authentik/blueprints/drayve-branding.yaml`, mounted read-only into `authentik-worker` at `/blueprints/custom`. An own blueprint (not an API call) because authentik resets the stock brand and flows from its default blueprints on updates; the bootstrap re-applies the drayve blueprint on every deploy, so it wins again.
- **Brand:** the existing default brand (`default: true`, domain `authentik-default`) is adjusted, never a second one created. `attributes` of that brand are replaced as a whole (only `settings.theme.base` is written).
- **Flow:** only the `title` of the existing `default-authentication-flow` is set.
- **Files:** read from `dir` on the controller, staged in `<deploy_dir>/authentik/branding/` and streamed into the data volume at `/data/media/public/drayve-branding/` (authentik's media storage; the blueprint refers to `drayve-branding/<file>`). The Authentik image (up to 2026.8.x) links `/data/media` to `/media`, which lies in the container layer and not in the volume; media would be lost on every container recreate or image change (goauthentik/authentik#20270, upstream fix goauthentik/authentik#24351 in 2027.2). The role therefore replaces the symlink in the `authentik_data` volume by a real directory on the first deploy (existing media is copied over, idempotent, `roles/authentik/files/migrate-media.sh`). This step can be removed once all sites run an image without the symlink (>= 2027.2) and it has run once. `css` is embedded, not uploaded.
- **App icons:** an entry per slug with a `!Find` condition, so it only updates an application that exists (the bootstrap creates `whoami`, `landing`, `traefik-dashboard`, `grafana`) and sets only `icon`. An unknown slug is silently skipped, an application is never created.
- Changing a file or the stack.yaml values takes effect with the next deploy. A failed blueprint fails the bootstrap with a pointer to the blueprint log (admin UI: Customization > Blueprints).

#### One central Authentik for many sites (`authentik_remote`)

`authentik_remote` protects a site without Authentik with the middleware `auth@file`, answered by
a **proxy outpost of its own**: drayve deploys the container `authentik-outpost`
(`ghcr.io/goauthentik/proxy`, tag = version of the central Authentik server) on the site's
Traefik network. The outpost connects to the central Authentik (`AUTHENTIK_HOST`, token from the
site's sops secrets) and fetches its provider configuration from there. The site needs no shared
domain with the central Authentik: the session cookie is set for the protected app's own host, so
buckbeak (`*.buckbeak.ewaldshof.de`) and genua (`*.authbox.de`) can use `auth.authbox.org`. This is
the documented path for remote sites (Authentik docs, [Manual outpost deployment in Docker
Compose](https://docs.goauthentik.io/add-secure-apps/outposts/manual-deploy-docker-compose/) and
[Traefik](https://docs.goauthentik.io/add-secure-apps/providers/proxy/server_traefik/)).

Site (`mon.example.org`):

```yaml
stack:
  domain: mon.example.org
auth:
  provider: authentik_remote
  remote:
    authentik_url: https://auth.authbox.org   # central Authentik, https origin
    portal_url: https://auth.authbox.org      # optional, landing-page link
```

Site secret (sops, see `make secrets-template`; **not generated**, the value comes from the central Authentik):

```yaml
authentik_outpost_token: "<token of the site's outpost>"
```

What drayve renders:

- Compose service `authentik-outpost` (`AUTHENTIK_HOST` = `authentik_url`, `AUTHENTIK_INSECURE=false`,
  `AUTHENTIK_TOKEN` from `.env`), no published ports. Image: `authentik_outpost_image` (default
  `ghcr.io/goauthentik/proxy:2026.8.7`, pinned; **bump it together with the central Authentik**, the
  outpost version must match the server).
- Traefik middleware `auth@file`: forwardAuth against `http://authentik-outpost:9000/outpost.goauthentik.io/auth/traefik`
  with `trustForwardHeader`; passes `X-authentik-username`, `X-authentik-groups`, `X-authentik-email`
  and `X-authentik-uid` to the protected service. Client-sent `X-authentik-*` headers are stripped first, in the hyphen and the underscore form (`X_authentik_username`; WSGI/CGI backends read both alike).
- Router `authentik-outpost` (priority 5000): `PathPrefix(/outpost.goauthentik.io/)` on every protected
  host of the site (sub-hosts of `stack.domain`, the apex, and `hosts.traefik` / `hosts.landing` when
  they sit elsewhere) goes to the outpost. This is the callback of the single-application mode.

To set up on the central Authentik (not done by drayve):

1. **Outpost:** *Applications → Outposts → Create*, type **Proxy**, integration **none / manual**
   (no Docker or Kubernetes integration), one outpost per site. Copy its **token** (*Outpost
   token*, shown via the outpost's "View deployment info") into the site's secrets as
   `authentik_outpost_token`.
2. **Per protected app** (each host: `traefik`, `landing`, `grafana`, every app behind `auth@file`):
   a *Proxy Provider* in mode **Forward auth (single application)**, *External host* = the app
   URL (e.g. `https://grafana.mon.example.org`), assigned to the site's outpost.
3. **Application** that uses the provider, with a **policy binding** (group or user) that says who
   may sign in. Single-application mode allows different policies per host.

Notes:

- The outpost fetches its configuration from the central Authentik, and the app's login redirect
  goes to the central Authentik, so the site must reach `authentik_url` over HTTPS (public name,
  valid certificate; `AUTHENTIK_INSECURE=false`).
- Grafana on an `authentik_remote` host gets no OIDC login: it keeps its own login form and admin
  account behind `auth@file` . It needs its own proxy provider (step 2).
- Fail-closed: when the central Authentik, the outpost or the link is down,
  every router behind `auth@file` is unreachable. A protected host without a provider on the
  site's outpost is refused as well.
- Log out on `https://<protected host>/outpost.goauthentik.io/sign_out`.
- `make validate`, `deploy-check-fast` and `deploy.yml` abort when `authentik_url` is missing, is not
  an `https://` origin (no path, query or fragment), or when the removed keys `forward_auth_url` /
  `cookie_domain` are set. They do not check that `authentik_outpost_token` is set: the secrets role of the deploy aborts early when it is missing or empty.

#### Behaviour when the auth backend is unavailable

The `auth@file` forwardAuth middleware is fail-closed by design: if the Authentik server (or,
with `authentik_remote`, the outpost or the link to the central Authentik) does not answer,
Traefik returns an error and every router behind `auth@file` is unreachable, including for
users with a valid session. This is deliberate: fail-open would expose the protected services.
Monitor the auth backend from outside (e.g. a Blackbox probe; `grafana_health_allowlist` below
gives an unauthenticated health endpoint for such a probe).

### `monitoring`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `profile` | string | `none` | `full` (~800MB) — Grafana, Prometheus, Loki, Alloy, cAdvisor, node_exporter. `light` (~50MB) — node_exporter + Alloy only. `none` — no monitoring |
| `loki_url` | string | `http://loki:3100/...` | Loki push URL for Alloy. **Required** for `light` profile (no local Loki). Defaults to local Loki for `full` profile |
| `loki_basic_auth_user` | string | — | HTTP Basic-Auth username for the Alloy Loki client (e.g. an external Loki behind Basic-Auth). Password goes in `secrets.yml` as `monitoring_loki_basic_auth_password`, never here. Empty (default) — no Basic-Auth block rendered |
| `loki_host_label` | string | — | `external_labels.host` value sent with every log line to Loki — use when several hosts push into the same external Loki. Empty (default) — no label rendered |
| `grafana` | bool | — | Override Grafana on/off regardless of profile |
| `prometheus` | bool | — | Override Prometheus on/off |
| `loki` | bool | — | Override Loki on/off |
| `cadvisor` | bool | — | Override cAdvisor on/off |
| `node_exporter` | bool | — | Override node_exporter on/off |

**Extra log files (`monitoring_extra_log_files`, top level in `stack.yaml`):** list of `{job, path}`. Alloy ships each file to Loki with the label `job: <job>` next to the Docker container logs (labels `container`, `service`, optional `host`). `path` is absolute and below `/var/log` (mounted read-only into the `alloy` container); globs are allowed.

```yaml
monitoring_extra_log_files:
  - job: kedge
    path: /var/log/kedge.log
```

The former key `monitoring_promtail_extra_scrape_configs` (raw scrape configs of the replaced log collector) is no longer read; a deploy that still sets it stops with a message naming the replacement.

#### Grafana alert delivery (Ansible variables)

Alert delivery is off by default. These are plain Ansible variables (set them in `stack.yaml` or `hosts.yaml`; secrets in `secrets.yml`):

| Variable | Default | Description |
|----------|---------|-------------|
| `grafana_alert_email_to` | — | Recipient of the alert mail. Required when `grafana_smtp_host` (secret) is set |
| `grafana_alert_slack_channel` | — | Slack channel (ID or `#name`) for alerts. Required when `grafana_slack_token` (secret) is set. Without SMTP (`grafana_smtp_host` empty) all severities go to this channel: `severity=critical` through the contact point `slack-critical`, everything else through `slack-default`. With SMTP only `severity=critical` goes to Slack |
| `grafana_alert_slack_username` | `drayve` | Display name the Slack bot posts under |

#### Central log ingest and sender buffer (Ansible variables)

A host with a local Loki can act as a monitoring centre for other hosts; a sender can buffer on disk while the link is down.

| Variable | Default | Description |
|----------|---------|-------------|
| `monitoring_loki_retention_period` | `168h` | Centre / any host with a local Loki: how long logs are kept (compactor retention). A duration (`336h`, `14d`, `2w`); 14 days is `336h`. Settable from `stack.yaml` like the other `monitoring_*` keys |
| `monitoring_loki_wal_max_age` | `""` | Sender: Alloy write-ahead log for the Loki client (`monitoring.loki_wal_max_age` also works). Empty: no buffering. A duration (`48h`): undeliverable lines wait in the `alloy_data` volume and are sent in order after an outage; lines older than this are dropped. Alloy v1.21.3 runs the WAL only at `--stability.level=experimental`; drayve adds the flag to the `alloy` command when this is set. Keep it below the receiver's retention and below Loki's `reject_old_samples_max_age` (7d); `scripts/validate-stack.py` refuses a value above `168h` |
| `monitoring_log_mask_ips` | `false` | Sender: `true` replaces every IPv4 and IPv6 address in the log line by `[ip]` before Alloy sends it, private addresses included; a port behind it stays (`[ip]:443`, `[[ip]]:443`). Applies to container logs and `monitoring_extra_log_files`, ahead of the write-ahead log. Logs on the host itself (`docker logs`, the files) stay unchanged and still contain the addresses. Details below |
| `monitoring_loki_ingest_enabled` | `false` | Centre: publish a Loki ingest through Traefik. Only `POST /loki/api/v1/push` on `monitoring_loki_ingest_host` reaches Loki (basic auth, body and rate limit); every other path or method on that host answers `403`, so Loki's read API is never reachable from outside. Needs a local Loki; the deploy stops without host, entrypoint or users |
| `monitoring_loki_ingest_host` | `""` | FQDN of the ingest router. Needs its own DNS record and certificate |
| `monitoring_alloy_extra_hosts` | `[]` | Sender: extra `/etc/hosts` entries (`name:IP`) for the `alloy` container, for an ingest name that resolves only inside a tunnel or LAN |
| `monitoring_loki_ingest_entrypoint` | `websecure` | Entrypoint(s) of the ingest routers (comma-separated list allowed). Use an extra entrypoint (`traefik_extra_entrypoints`) to make the ingest reachable from a tunnel only |
| `monitoring_loki_ingest_allowlist` | `[]` | Optional source IPs / CIDRs checked before the login |
| `monitoring_loki_ingest_users` | `[]` | **Secret** (`secrets.yml`): htpasswd lines `name:<bcrypt hash>` (`$2y$`/`$2b$`/`$2a$`), one per sender. Plain passwords, `{SHA}` and `apr1` (MD5) are refused. Use long generated passwords (`openssl rand -base64 24`) and `htpasswd -nbB -C 12` |
| `monitoring_loki_ingest_max_body_bytes` | `10485760` | Largest accepted push body |
| `monitoring_loki_ingest_rate_average` / `_burst` | `20` / `60` | Per-source requests per second |

`scripts/validate-stack.py` refuses half-finished settings before a deploy: ingest without a valid `monitoring_loki_ingest_host`, without a local Loki, with a host that equals a built-in service host, a malformed entrypoint, allowlist, WAL age, retention or `extra_hosts` entry. The login secret lives in `secrets.yml`, so the monitoring role asserts it at deploy time (non-empty list of bcrypt htpasswd lines).

**IP masking (`monitoring_log_mask_ips`):** the pattern prefers masking too much. Also masked: version numbers with four or more parts (`Chrome/143.0.0.0`), hex sequences of eight or more colon-separated groups (key fingerprints), a lone `::`, and a port appended to an IPv6 address without brackets. Kept: times, dates, MAC addresses, hashes, three-part versions. Not recognised: addresses in another notation, e.g. with dashes in a provider host name (`203-0-113-9.example.net`), as a plain number, or an IPv6 address with URL-encoded colons (`2a01%3A4f8%3A%3A1`). Host names, user names and other personal data are not touched, labels neither. Lines that Alloy had already sent or buffered in the write-ahead log before the switch was turned on are not changed.

The sender side is unchanged: `monitoring.loki_url` (`https://<ingest host>/loki/api/v1/push`), `loki_basic_auth_user` and, in `secrets.yml`, `monitoring_loki_basic_auth_password`.

#### Loki limits and Grafana health endpoint (Ansible variables)

| Variable | Default | Description |
|----------|---------|-------------|
| `monitoring_loki_max_entries_limit_per_query` | `5000` | Loki `limits_config.max_entries_limit_per_query`. Default = Loki upstream default of the pinned version (3.3.2). Lower it if queries over long log lines exhaust `mem_loki` |
| `monitoring_loki_max_query_series` | `500` | Loki `limits_config.max_query_series`. Default = Loki upstream default of the pinned version (3.3.2) |
| `mem_loki` | `1g` | Memory limit of the Loki container (was `512m` until 0.8.13, where one query with `limit=5000` over 16 KiB lines got Loki OOM-killed) |
| `grafana_health_allowlist` | `[]` | List of IPs/CIDRs allowed to call Grafana `/api/health` **without** `auth@file`, e.g. for a monitoring probe. Empty: no extra router, nothing changes. Set: an extra Traefik router (`grafana-health`, priority 1000) matches exactly `Host(grafana.<domain>) && Path(/api/health)` (no prefix) with an `ipAllowList` middleware; all other paths stay behind `auth@file`. Behind a proxy or CDN Traefik sees the proxy address, not the client |

### `security`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `crowdsec` | bool | `true` | Deploy CrowdSec + Traefik bouncer plugin |
| `trusted_proxies` | list of strings | `[]` | IPv4/IPv6 addresses or networks added to Traefik's `forwardedHeaders.trustedIPs` next to `172.16.0.0/12`. For a host behind another proxy: that proxy's public IP as `/32`. Prefix length 0, IPv4 networks shorter than `/8`, IPv6 networks shorter than `/16` and IPv4-mapped IPv6 (`::ffff:0:0/96`, write it as IPv4) are rejected |
| `crowdsec_whitelist_expressions` | list of strings | `[]` | CrowdSec whitelist expressions (`whitelist.expression`), rendered next to the IP list `crowdsec_whitelist` into `crowdsec/whitelist.yaml`. See "CrowdSec whitelist expressions" below |

#### CrowdSec whitelist expressions

An expression is evaluated per log event; if it is true, the event never reaches
the scenarios. With Traefik's common log format (what this stack configures)
the event has the router name (`evt.Meta.traefik_router_name`), method
(`evt.Meta.http_verb`), path (`evt.Meta.http_path`) and status, but **no host
name** (`target_fqdn` is only filled from the JSON access log). Pin the router
name instead, and keep the expression as narrow as the problem.

Example: the Nextcloud frontend polls `user_status` for every user shown in the
UI (dozens of GETs per second, partly 404) and trips
`crowdsecurity/http-crawl-non_statics` and `crowdsecurity/http-probing`:

```yaml
security:
  crowdsec_whitelist_expressions:
    - >-
      evt.Meta.traefik_router_name startsWith 'nextcloud@'
      && evt.Meta.http_verb == 'GET'
      && evt.Meta.http_status in ['200','404']
      && evt.Meta.http_path matches '^/ocs/v2\\.php/apps/user_status/api/v1/statuses/[A-Za-z0-9._@-]+$'
```

Why so narrow: `evt.Meta.http_path` is the raw request path including the query
string, and an event that is whitelisted is invisible to *all* scenarios,
including the CVE and path-traversal ones. The anchored pattern therefore allows
only a plain user name after the prefix (no `?`, no `%`, no further `/`), and the
status is limited to 200/404 so 401/403 floods keep counting. User names with
other characters fall outside the exception and are counted as before (the safe
direction).

Entries must be non-empty single-line strings (the schema rejects anything
else). Before a changed whitelist file replaces the live one, the deploy
compiles it with the stack's CrowdSec image in a throw-away container
(`crowdsec -t`); a syntax or type error aborts the run with CrowdSec's message
and leaves the running container untouched. Always compare against a literal on
the right-hand side: `startsWith` with a missing field on both sides is true.

The router name is whatever your compose labels call the router
(`traefik.http.routers.<name>`; the Docker provider appends `@docker`).
A functional check against real CrowdSec lives in
`tests/crowdsec/test-whitelist-expression.sh`.

### `headers`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `clacks` | bool | `false` | Send `X-Clacks-Overhead: GNU Terry Pratchett` on every response served through Traefik (middleware `clacks@file` on the `websecure` entrypoint) |

### `secrets`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `mode` | string | `quickstart` | `quickstart` — auto-generate random secrets in plaintext. `sops` — encrypted secrets via AGE + SOPS |

### `backup`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `enabled` | bool | `true` | Enable backup |
| `schedule` | string | `0 3 * * *` | Cron expression |
| `target` | string | `local` | `kedge` (recommended), `local`, `sftp` |

### `extra_files`

Out-of-band static config files for services in `compose.override.yml` that
Drayve does not template — e.g. an `nginx.conf` for a reverse-proxy sidecar, a
hand-maintained `.htpasswd`, a `redis.conf`. Each entry is copied from
`deploy/<host>/<src>` on the controller to `<deploy_dir>/<dest>` on the target
host **before `docker compose up`**, so bind-mounts in the override resolve.

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `src` | string | — (required) | Path relative to `deploy/<host>/` on the controller. Must exist locally; a missing src fails the deploy early (before compose up), not as a downstream container crash. No leading `/`, no `..`. |
| `dest` | string | value of `src` | Path relative to the deploy dir on the target host. No leading `/`, no `..`. |
| `mode` | string | `0644` | Octal file mode on the target host. |

```yaml
extra_files:
  - src: caddy/Caddyfile          # → <deploy_dir>/caddy/Caddyfile on the host
  - src: api/.htpasswd
    dest: api/.htpasswd
    mode: "0640"
```

The matching bind-mount in `deploy/<host>/compose.override.yml`:

```yaml
services:
  caddy:
    volumes:
      - ./caddy/Caddyfile:/etc/caddy/Caddyfile:ro
```

Drayve ships the file verbatim — it does not parse or validate the content.
Treat secrets in `extra_files` like any other deploy-dir state: if the file
holds credentials, keep it out of the public repo and under your SOPS/secrets
discipline.

### Landing page

The landing page is auto-generated at deploy time by scanning `services/*/compose.yml` for `drayve.landing.*` Docker labels. No configuration in `stack.yaml` needed.

Services declare their landing page presence via labels in their `compose.yml`:

```yaml
labels:
  drayve.landing.name: "Nextcloud"
  drayve.landing.icon: "cloud"
  drayve.landing.category: "Collaboration"
```

No labels → service does not appear on the landing page.

## Ansible defaults

Beyond `stack.yaml`, Ansible role defaults can be overridden in `ansible/inventory/group_vars/all/vars.yml` or per-host in `host_vars/<name>/`:

| Variable | Default | Description |
|----------|---------|-------------|
| `drayve_root` | `/opt/drayve` | Base directory on the server |
| `drayve_user` | `drayve` | System user for running services |
| `drayve_uid` | `1000` | UID/GID for the drayve user |
| `swap_size_mb` | `2048` | Swap file size |
| `acme_email` | — | Set via `stack.acme_email` (see above) |
| `ssh_password_auth` | `no` | SSH password authentication |
| `ssh_root_login` | `prohibit-password` | SSH root login policy |
| `mem_*` | varies | Memory limits per container (e.g. `mem_grafana: 256m`; `mem_loki` is `1g`) |
| `traefik_access_log_drop_client_ip` | `false` | `true`: the Traefik access log drops `ClientHost`, `ClientAddr`, `ClientUsername` and logs no request header (so no `X-Forwarded-For`). CrowdSec reads the client IP from this log, so detection finds nothing to act on; combine with `security.crowdsec: false` |
| `traefik_access_log_drop_request_path` | `false` | `true`: the Traefik access log drops the `RequestPath` field. It holds the query string, so tokens passed as parameters (e.g. Jellyfin `?api_key=`) are written to the log in clear text. Usage per router stays countable through `RouterName` and the Prometheus metrics. Independent of `traefik_access_log_drop_client_ip`; if CrowdSec parses this access log, its scenarios that match on the request path have no path to match |
| `traefik_bind_address` | `""` | Host address that Traefik's ports 80 and 443 are published on (`"10.0.0.5:80:80"`, `"10.0.0.5:443:443"`) instead of all addresses. IPv4, or IPv6 in brackets. Empty = all addresses. The bouncer watchdog probes Traefik on this address, unless `bouncer_watchdog_resolve_ip` is set |
| `traefik_max_header_bytes` | `65536` | Maximum size of the request headers in bytes, on every entrypoint (`web`, `websecure`, extra). Larger requests get 431 (over HTTP/2 the connection may be closed instead). `0` keeps Traefik's own default of 1 MiB; otherwise at least `8192`. Limits memory per request, not the number of connections |
| `traefik_entrypoint_allowlist` | `[]` | List of IPs / CIDRs. Not empty: `ipAllowList` middleware `entrypoint-allowlist@file` (file `entrypoint-allowlists.yml` in the Traefik dynamic dir) as the **first** middleware of the `websecure` entrypoint, before CrowdSec and Clacks. Other source addresses get 403. The `web` entrypoint (port 80, redirect only) is not restricted |
| `traefik_extra_entrypoints` | `[]` | Additional entrypoints bound separately. Each item: `name` (`[a-z0-9-]+`, not `web`, `websecure`, `traefik`), `host_ip`, `host_port`, `container_port` (not 80/443; published as `<host_ip>:<host_port>:<container_port>`), optional `allowlist` (IPs / CIDRs, middleware `<name>-allowlist@file`). TLS is set per router, as with `websecure`; a router picks the entrypoint with the label `traefik.http.routers.<x>.entrypoints=<name>`. `clacks@file` applies when `headers.clacks` is on; CrowdSec does not. `X-Forwarded-For` from such an entrypoint is not trusted. Names and container ports must be unique |

## Pinned images and how to bump them

Every container image drayve deploys is pinned to exact versions, not to floating tags. A floating tag lets a breaking change in unannounced: a floating `lldap:stable` was involved in an auth outage in 2026-07.

| Image | Pinned to | Where the version lives | Scenario to run when bumping |
|-------|-----------|-------------------------|------------------------------|
| Traefik | `traefik:v3.7.22` | `traefik_image` in `ansible/roles/traefik/defaults/main.yml`; fallback in `ansible/templates/docker-compose.yml.j2` | `basic` |
| CrowdSec | `crowdsecurity/crowdsec:v1.8.2` | `crowdsec_image` in `ansible/inventory/group_vars/all/vars.yml`; fallback in `ansible/templates/docker-compose.yml.j2` | `basic` |
| Landing page (nginx) | `nginx:1.31.11-alpine` | `landing_image` in `ansible/inventory/group_vars/all/vars.yml`; fallback in `ansible/templates/docker-compose.yml.j2` | `basic` |
| lldap | `lldap/lldap:v0.6.4` | `lldap_image` in `ansible/inventory/group_vars/all/vars.yml`; fallback in `ansible/templates/docker-compose.yml.j2`; `molecule/authentik-ldap/molecule.yml` | `authentik-ldap` |
| Authentik | `ghcr.io/goauthentik/server:2026.8.7` | `authentik_image` in `ansible/inventory/group_vars/all/vars.yml`; fallback in `ansible/templates/docker-compose.yml.j2`; `molecule/authentik*/molecule.yml` | `authentik` |
| Authentik proxy outpost (`authentik_remote`) | `ghcr.io/goauthentik/proxy:2026.8.7` | `authentik_outpost_image` in `ansible/inventory/group_vars/all/vars.yml`; fallback in `ansible/templates/docker-compose.yml.j2`; same version as the central Authentik server | — |
| Authentik Postgres | `postgres:16.16-alpine` | `authentik_pg_image` in `ansible/inventory/group_vars/all/vars.yml`; fallback in `ansible/templates/docker-compose.yml.j2`; `molecule/authentik*/molecule.yml` | `authentik` |
| Authentik Redis | `redis:7.4.11-alpine` | `authentik_redis_image` in `ansible/inventory/group_vars/all/vars.yml`; fallback in `ansible/templates/docker-compose.yml.j2`; `molecule/authentik*/molecule.yml` | `authentik` |
| Grafana | `grafana/grafana:12.4.12` | `grafana_image` in `ansible/inventory/group_vars/all/vars.yml` and every `molecule/*/molecule.yml` | `authentik` (login) |
| Prometheus | `prom/prometheus:v3.15.1` | `prometheus_image` in `ansible/inventory/group_vars/all/vars.yml` and every `molecule/*/molecule.yml` | `basic` |
| Loki | `grafana/loki:3.7.9` | `loki_image` in `ansible/inventory/group_vars/all/vars.yml` and every `molecule/*/molecule.yml` | `basic` |
| Alloy | `grafana/alloy:v1.21.3` | `alloy_image` in `ansible/inventory/group_vars/all/vars.yml` and every `molecule/*/molecule.yml` | `basic` |
| node-exporter | `prom/node-exporter:v1.13.1` | `node_exporter_image` in `ansible/inventory/group_vars/all/vars.yml` and every `molecule/*/molecule.yml` | `basic` |
| cAdvisor | `ghcr.io/google/cadvisor:0.60.6` | `cadvisor_image` in `ansible/inventory/group_vars/all/vars.yml` and every `molecule/*/molecule.yml` | `basic` |

Postgres and Redis belong to Authentik: bump them only inside their major line (16.x, 7.x). A Postgres major change needs a data migration and is not a plain version bump.

To bump one:

1. Change the version in every place listed above (default, compose fallback, molecule scenarios).
2. Check the tag exists exactly like that, for `linux/amd64` and `linux/arm64`, e.g. `https://hub.docker.com/v2/repositories/<repo>/tags/<tag>` (`images[].architecture`; official images live under `library/<name>`). If one architecture is missing, do not bump.
3. Run the scenario named in the table — see `docs/testing.md`.
4. Add a line to `CHANGELOG.md` including the upgrade note for existing hosts.
5. `pytest tests/python/test_pinned_images.py` rejects `latest`, `stable`, bare `alpine`, bare major/minor lines (`4.39`, `v3.6`, `16-alpine`), literal image references in the compose template and default/fallback mismatches. A new `*_image` variable must be registered in that test.

Consequence: security fixes in these images no longer arrive by themselves. Watching upstream releases and bumping is now a manual job.

## Examples

- `deploy/_example/stack.yaml` — default template (used by `make init`)
- `examples/stack-minimal.yaml` — smallest useful config
- `examples/stack-full.yaml` — enterprise setup with Authentik, SOPS, storagebox backup
