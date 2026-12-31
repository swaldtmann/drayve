# Changelog

All notable changes to this project will be documented in this file.

Identifiers such as CW-W-123 refer to the maintainer's internal tracker.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Security
- Traefik limits request headers to 64 KiB on every entrypoint (`traefik_max_header_bytes`, default `65536`); larger requests get 431 (over HTTP/2 the connection may be closed instead). Before, Traefik's default of 1 MiB per request applied, so a few hundred unfinished requests could exceed the container's memory limit. The effect is calculated, not load-tested, and the number of connections is still not limited. Raise the value for apps that need larger headers; `0` restores the old behaviour.

### Fixed
- The bouncer watchdog follows `traefik_bind_address`: `bouncer_watchdog_resolve_ip` now defaults to that address when it is set (`0.0.0.0` and `[::]` map to loopback), else to `127.0.0.1` as before. Before, the watchdog kept probing `127.0.0.1`, where a Traefik bound to one address does not listen, and restarted Traefik in a loop. An explicit `bouncer_watchdog_resolve_ip` (also `""`) still wins.

## [0.19.2] - 2026-12-28

### Added
- `auth.ldap.password_writeback` (default `false`): with `true`, a password changed in Authentik is also written to the LDAP server (`sync_users_password` of the LDAP source). Before, the bootstrap set this to off on every deploy, also when it had been switched on by hand, and the old LDAP password stayed valid after a change. Sites that switched it on by hand must set the key, otherwise the next deploy still turns it off. The bind account needs write access to `userPassword`; drayve does not set that up. `validate-stack` and the Ansible preflight refuse non-booleans. See `docs/configuration.md`.

### Security
- The deploy directory (`/opt/drayve/deploy/stack`) is created with mode `0750` instead of `0755`, so other local accounts cannot read rendered configs there. Before, every deploy also reset a stricter mode set by hand. Local accounts outside the `drayve` group that read files in this directory lose access.

## [0.19.1] - 2026-12-28

### Changed
- kedge default `backup_kedge_version` raised from `v0.5.1` to `v0.6.4`: volumes are resolved by the exact compose name. Before, on a host with several stacks, a backup could contain another stack's volume. Also new since `v0.5.1`: only services that were running before are started again after a backup, `restore.sh` exits 1 when a database import failed, and each run writes `/var/lib/kedge/<stack>.version`. Takes effect with `make backup-deploy`; sites that set `backup_kedge_version` keep their pin.
- Molecule scenario `backup-kedge` installs the role default instead of an old fixed version, so the release gate tests what drayve ships.
- `examples/log-agent`: container logs and the systemd journal go through the same IP masking as `monitoring_log_mask_ips` (always on), so no address reaches the write-ahead log or the centre. A test keeps the block byte-identical to the role. Existing copies of the example need the new `config.alloy`.
- `examples/log-agent`: Alloy runs with `--disable-reporting`, so it sends no usage report to Grafana Labs.

## [0.19.0] - 2026-12-26

### Added
- `monitoring_log_mask_ips` (default `false`): Alloy replaces every IPv4 and IPv6 address in log lines (container logs and `monitoring_extra_log_files`) by `[ip]` before they are sent or buffered in the write-ahead log, for hosts that ship logs to another host. Logs on the host itself stay unchanged. Off, the rendered Alloy config is byte-identical. `validate-stack` and the monitoring role refuse non-booleans. Known limits: `docs/configuration.md`.

## [0.18.1] - 2026-12-26

### Fixed
- Grafana alerting with Slack but without SMTP (`grafana_slack_token` set, `grafana_smtp_host` empty): Grafana 12.4 with a database created by 12.4 exited at start in a restart loop, because the root policy named the built-in contact point `grafana-default-email`, which is called `empty` since 12.4 (databases created by 12.3 still have the old name and kept working). The root receiver is now drayve's own contact point `slack-default` (same channel, token and text as `slack-critical`, the title carries the severity), so it no longer depends on a built-in name. All severities now reach `grafana_alert_slack_channel`; `severity=critical` still goes through `slack-critical`, without duplicates. With SMTP the rendered files are unchanged.

### Changed
- Deploy: with Grafana enabled, the last step of the deploy role waits up to about 3 minutes for HTTP 200 from Grafana's `/api/health` and fails the deploy with the container state and the last error lines of the Grafana log. Before, a Grafana in a restart loop ended with `failed=0`. It also runs with `--tags monitoring`; check mode skips it.
- Molecule: `integration` now runs Grafana with Slack without SMTP, `basic` with SMTP + Slack; both check health, restart count and the active root receiver. No scenario had alert delivery configured before.

## [0.18.0] - 2026-12-23

### Security
- Authentik server and proxy outpost 2026.8.6 -> 2026.8.7. Fixes among others GHSA-jw8g-8f5p-9pwm, GHSA-hp5v-fgcf-jhrh, GHSA-55mc-jpww-xm3p (critical) and GHSA-j3px-vjgh-6p6f (auth bypass in the proxy provider). Sites with `authentik_remote` should update the central Authentik first, then the outposts.

### Fixed
- Alloy Loki sender with the WAL on (`monitoring_loki_wal_max_age`, `examples/log-agent`): the `endpoint` now sets `max_backoff_retries = 0` and `max_backoff_period = "30s"`. With Alloy's defaults (10 retries, backoff up to 5 min) a batch was dropped after about 8.5 min of outage, and delivery after the receiver's return could take minutes. Without the WAL the rendered config is unchanged.
- Authentik: media (branding logo/favicon/app icons, anything uploaded in the UI) no longer dies with the container. The image links `/data/media` to `/media`, which lies in the container layer, so a recreate or image change dropped everything written there (goauthentik/authentik#20270; upstream fix #24351, milestone 2027.2). The authentik role's post-deploy now replaces that symlink inside the `authentik_data` volume by a real directory (copying existing media over, owner/mode of the image's authentik user), idempotently, before the branding files are installed. No new volume, no compose change; the layout equals upstream's own compose (`./data:/data`) and stays valid with 2027.2. The step can be dropped once all sites run an image without the symlink (>= 2027.2) and it has run once.

### Changed
- Monitoring centre ingest: `validate-stack` refuses `monitoring_loki_wal_max_age` above 168h (Loki's `reject_old_samples_max_age`; Loki would answer 400 and Alloy would drop the buffered lines silently). The ingest login accepts bcrypt hashes only, `apr1` (MD5) is refused. The deny middleware allows 192.0.2.0/32 (TEST-NET-1) instead of 127.0.0.1, so it cannot fail open behind a local proxy.

### Added
- Monitoring centre: `monitoring_loki_ingest_enabled` publishes a Loki ingest through Traefik for other hosts. Only `POST /loki/api/v1/push` on `monitoring_loki_ingest_host` reaches Loki (basic auth from `secrets.yml` `monitoring_loki_ingest_users`, body and rate limit); every other path or method on that host answers 403. Off by default. Optional own entrypoint (`monitoring_loki_ingest_entrypoint`) and source allowlist.
- Sender buffer: `monitoring_loki_wal_max_age` turns on Alloy's write-ahead log for the Loki client. Alloy v1.21.3 only runs it at `--stability.level=experimental`; the compose command adds the flag when the option is set. Off by default, the Alloy config stays byte-identical.
- Sender: `monitoring_alloy_extra_hosts` adds `extra_hosts` (`name:IP`) to the alloy container, for an ingest name that resolves only inside a tunnel or LAN.
- `scripts/validate-stack.py` checks the monitoring centre / sender keys (`monitoring_loki_ingest_*`, `monitoring_loki_wal_max_age`, `monitoring_alloy_extra_hosts`) and the new schema key `monitoring_loki_retention_period` (e.g. `336h` = 14 days); the monitoring role asserts the retention format. Half-finished ingest settings fail before a deploy.
- Molecule scenario `monitoring-centre` (release gate g2, `make test-monitoring-centre`): real requests against the Loki ingest on a monitoring centre (401 without/with wrong login, 204 with login and the line found in Loki, no 2xx for GET/other methods/path variants, 403 for read paths, no host port) and an Alloy sender whose target is down first (WAL fills, lines arrive once the target is back).

## [0.17.0] - 2026-12-19

### Added
- Optional Authentik branding via `auth.branding` in `stack.yaml` (`dir`, `title`, `flow_title`, `logo`, `favicon`, `css`, `theme`, `app_icons`): the role renders an own blueprint (`/blueprints/custom/drayve-branding.yaml`, mounted read-only into the worker) that adjusts the default brand, sets the title of `default-authentication-flow` and the icon of existing applications, and ships the files into the authentik media storage. The bootstrap re-applies the blueprint on every deploy. Without the block nothing is rendered, copied or mounted. See `docs/configuration.md`.
- Release gate: the final tag `vX.Y.Z` no longer repeats the full Molecule matrix if the highest rc tag of that version was green for both groups (g1 and g2, read from the Forgejo commit statuses of exactly that commit), is an ancestor, and only documentation changed since (`CHANGELOG.md`, root `*.md`, `docs/`). Any doubt runs the full matrix, rc tags always run it, and `workflow_dispatch` on the tag ref forces it. Decision and reason are in the job log (`scripts/release-gate-decide.py`, `docs/testing.md`).

### Changed
- **BREAKING:** The default monitoring profile is now `none` (was `full`). A site whose `stack.yaml` has no `monitoring.profile` no longer gets Grafana, Prometheus, Loki, Alloy, cAdvisor and node_exporter. **Migration:** sites that relied on the default set `monitoring.profile: full` explicitly before updating; sites that already set a profile are unaffected. The templates for new sites (`examples/stack-minimal.yaml`, used by `make init`, and `deploy/_example/stack.yaml`) also use `none`; the minimal one used `light` without a `loki_url`, so Alloy had no reachable target.
- Default `mem_cadvisor` raised from `64m` to `192m`. 64m ran into a memcg-OOM restart loop on every `full` monitoring host (~25 containers; prod-lancre: 14,473 restarts in 9 days); 192m runs stable on prod-cloud since 2026-09 and on prod-lancre since 2026-12-15. Sites that set `mem_cadvisor` themselves are unaffected; the Molecule scenarios keep their explicit `64m`.

## [0.16.0] - 2026-12-15

### Removed
- **BREAKING:** Authelia is gone as an auth provider. `auth.provider: authelia` and `auth.provider: authelia_remote` are refused by `make validate` and the deploy preflight with the message "auth.provider=... was removed", before anything is written. Removed with it: the `authelia` role, the Authelia config templates, the declarative OIDC client settings (`auth.oidc_clients`, `auth.authorization_policies`, `auth.claims_policies`), `auth.access_control`, `auth.users`, `auth.cookie_domain`, `auth.portal_url`, `auth.session_*`, `auth.remote.forward_auth_url`, the `authelia_*` secrets and `.env` lines, `mem_authelia`, `docs/auth-oidc-clients.md`, the examples `stack-authelia-*.yaml`, and the Molecule scenarios `authelia` and `authelia-file` (release gate: 12 -> 10 scenarios, still two jobs) with their `make test-authelia*` targets. **Migration:** switch to `auth.provider: authentik` (own Authentik) or `authentik_remote` (central Authentik, see `docs/configuration.md`) before updating; users and groups live in Authentik, not in `stack.yaml`. On a host that ran Authelia, the next deploy removes the stale `auth-authelia.yml` Traefik file and the orphaned container (`--remove-orphans`); the old `authelia/` directory and its data are not touched, remove them by hand once the new login works.
- `auth.lldap: true` is now accepted only together with `auth.provider: authentik` (LDAP source); the LLDAP role itself is unchanged.

### Added
- `consumer.mk`: new target `site-clean`, part of the `deploy-prod` prerequisites (after `vendor`, before `pre-snapshot`). `make deploy-prod` now aborts, listing the files, when the site repo has uncommitted changes to tracked files (`git status --porcelain --untracked-files=no`, the same check the version file uses for its `dirty` marker). Commit before deploying so the deployed state matches a commit; emergency override: `ALLOW_DIRTY=1` (warning only). Sites that override `deploy-prod` but use `$(DEPLOY_DEPS)` get the guard too. `deploy-check`/`backup-deploy` are unchanged.

## [0.15.1] - 2026-12-13

### Fixed
- Release gate: when a scenario fails in molecule `create` (test VM did not come up), the gate restarts that scenario once and marks it `RETRY-INFRA` in the log; failures in `converge`/`verify` still fail at once. On a `create` failure the gate saves `incus console --show-log` and `incus info` of the VM to the job log.
- Molecule (Incus) create: `cloud-init status --wait` is retried up to 3 times (10 s apart) when the Incus agent connection drops (rc 255); each retry logs `agent connection lost (rc 255), retry n/3`. A real cloud-init failure (rc 1, `status: error`) is not retried and still prints the diagnostics.

### Security
- Default image pins raised for security fixes: Traefik v3.7.19 -> v3.7.22, lldap v0.6.3 -> v0.6.4, nginx (landing page) 1.31.6-alpine -> 1.31.11-alpine, Authentik Postgres 16.15-alpine -> 16.16-alpine, node-exporter v1.12.1 -> v1.13.1. lldap v0.6.4 is a security release with changed defaults: HTTP and LDAP now bind to `::`, LDAP equality filters on list attributes return `UnwillingToPerform`, and new user/group attributes with the same name must share one type. drayve sets no bind address and creates no custom attributes; run the `authelia` and `authentik-ldap` scenarios before relying on it.

## [0.15.0] - 2026-12-11

### Fixed
- Molecule (Incus) create: on a prebaked image (`DRAYVE_MOLECULE_IMAGE_PREBAKED=1`, set by the gate workflows for `u24c-base`) cloud-init no longer runs `package_update`/`packages`, so test VMs make no apt request at boot; stock images behave as before. A failing `cloud-init status --wait` now prints `cloud-init status --long` and the log tails before the job fails.
- authentik / authentik_remote: the header strip `auth-strip-authentik-headers` now also clears the underscore form of every `X-authentik-*` header (`X_authentik_username`, ...). Go keeps these as separate headers, so a client could forge identity headers towards WSGI/CGI backends, which treat `-` and `_` alike.

### Added
- `auth.provider: authentik_remote`: a site without its own Authentik runs a proxy outpost container (`authentik-outpost`, `ghcr.io/goauthentik/proxy`, tag pinned to the central server version, `authentik_outpost_image`) that connects to a central Authentik on another host (`auth.remote.authentik_url`, https origin; token = sops secret `authentik_outpost_token`, env `AUTHENTIK_OUTPOST_TOKEN`). `auth@file` is a forwardAuth against that outpost, and a router `authentik-outpost` (priority 5000) sends `/outpost.goauthentik.io/` on every protected host to it (single-application mode). Works for sites under other domains than the central Authentik; no cookie domain. Optional `auth.remote.portal_url` for the landing page. `make validate` and the deploy preflight check `authentik_url` (https origin) and refuse the removed keys `forward_auth_url` / `cookie_domain`. Local `authentik`, `authelia` and `authelia_remote` unchanged. The secrets role aborts the deploy early when `authentik_outpost_token` is missing or empty. New example `examples/stack-authentik-remote.yaml`.

### Security
- Authentik forwardAuth (`authentik` and `authentik_remote`): `X-authentik-*` request headers sent by a client are removed before the `auth` middleware runs (`auth` is now a chain of a strip `headers` middleware and `auth-forward`; router labels unchanged). Previously a client could pass identity headers that Authentik does not overwrite (e.g. `X-authentik-entitlements`, or any name outside `authResponseHeaders`) through to the app. Authelia, basic and none unchanged.

## [0.14.0] - 2026-12-09

### Fixed
- authentik: the `authentik-outpost` Traefik router used the Traefik v2 `HostRegexp(\`{subdomain:...}.<domain>\`)` form, which v3 reads as a literal Go regex and never matches, so `/outpost.goauthentik.io/` (sign-out, callback, ping) fell through to the forwardAuth middleware (302 instead of 204). The rule is now v3 syntax (anchored, escaped regex), also covers the apex host (landing), and the router has an explicit `priority=5000`.

### Added
- docker role: optional `docker_registry_hosts` (`{registry: mirror-url}`) writes `/etc/docker/certs.d/<registry>/hosts.toml` (containerd hosts format, mirror first, origin as fallback) for registries other than Docker Hub. Empty by default: no change.
- Molecule base config: `DRAYVE_MOLECULE_GHCR_MIRROR` feeds `docker_registry_hosts` (`ghcr.io`) for every scenario.
- `release-gate-matrix.yml`: `workflow_dispatch` with input `groups` (`all`/`g1`/`g2`) to re-run a single matrix group; tag-push still runs both.

### Changed
- deploy role: `Docker compose pull` retries 3 times (20 s apart) on failure.
- Release-gate workflows use the persistent CI-host pull-through caches (`10.250.0.1:5000` Docker Hub, `:5001` ghcr.io) instead of the in-VM cache.

### Security
- Grafana `/metrics` is no longer reachable from outside through Traefik. With `auth_provider: authentik` the Grafana router has no forward-auth middleware, so the unauthenticated Prometheus endpoint was public. A dedicated `grafana-metrics` router (`PathPrefix(`/metrics`)`, priority 1000) now answers 403 to every client except loopback, in all auth modes. `/api/health` is unchanged.
- Grafana with `auth_provider: authentik` no longer sets `GF_AUTH_OAUTH_ALLOW_INSECURE_EMAIL_LOOKUP=true` (Grafana default: false). Authentik e-mail addresses are unverified and user-editable, so the flag allowed taking over an existing Grafana account by setting a foreign e-mail. Logins are matched by the OAuth identity; an existing local Grafana user that was never linked via OIDC is no longer linked by e-mail. The Authelia block is unchanged.
- Authentik: admins (superuser or member of `auth.admin_group`) without a second factor must set up TOTP at their next login instead of getting in with the password alone. The bootstrap adds its own authenticator-validate stage (`not_configured_action: configure`, own TOTP setup stage) to `default-authentication-flow`, bound by a policy that matches only admins without a device; other users and the blueprint-managed default stages are untouched, so authentik updates do not reset it. See `docs/configuration.md`.

## [0.13.0] - 2026-12-08

### Added
- `hosts:` block in `stack.yaml` (`auth`, `grafana`, `traefik`, `ldap`, `landing`) overrides the hostname of each built-in service. Default stays `<service>.<stack.domain>` (`landing`: the apex), so existing stacks render unchanged. Schema carries a hostname pattern; `make validate` rejects malformed names and unknown keys, and checks the Authelia portal host against the cookie domain. See `docs/configuration.md` for what a host outside `*.<stack.domain>` needs (DNS, certificate, cookie domain).
- `traefik_access_log_drop_request_path` (Ansible variable, default `false`): the Traefik access log drops the `RequestPath` field, which carries the query string and thus tokens such as Jellyfin `?api_key=`. Combinable with `traefik_access_log_drop_client_ip`. See `docs/configuration.md`.
- Four optional Traefik settings for LAN hosts (Ansible variables, all off by default; an unset stack renders unchanged): `traefik_access_log_drop_client_ip` (access log without client address), `traefik_bind_address` (publish 80/443 on one host address), `traefik_entrypoint_allowlist` (`ipAllowList` in front of the `websecure` entrypoint) and `traefik_extra_entrypoints` (additional, separately bound entrypoints with optional allowlist). Invalid values stop the deploy. See `docs/configuration.md`.

### Changed
- The hostnames are derived once (`drayve_hosts` in `ansible/vars/drayve_hosts.yml`, loaded by `vars_files` in the playbooks and every Molecule converge); compose, landing page, Authelia/Authentik config, bootstrap, preflight and `validate-stack.py` read it instead of rebuilding `<service>.<domain>`. A regression test fails when a hard-wired name returns.
- Authentik outpost router additionally matches `hosts.traefik` and `hosts.landing` when they sit outside `*.<stack.domain>`.

## [0.12.2] - 2026-11-26

### Fixed
- authentik bootstrap waits up to 300 s for the OAuth2 scope mappings (blueprints create them after `/-/health/ready/`); a fast first start aborted with "scope mappings missing".
- molecule `authentik-ldap`: LLDAP-compatible `user_filter` (`nsOrgPerson` is unknown to LLDAP and aborted the sync before groups); verifier expects group sync on. 389-DS defaults unchanged.

## [0.12.1] - 2026-11-25

### Fixed
- Molecule `basic` scenario: the Traefik logrotate assertion still expected `docker kill --signal="USR1"`, which
  0.12.0 replaced with `docker exec <container> sh -c 'kill -USR1 1'`. Test-only; no role change.

## [0.12.0] - 2026-11-25

**BREAKING:** `auth.provider: authentik` now requires `auth.admin_group`; stacks without it fail validation
(no default-allow). Authentik pinned to 2026.8.6.

### Fixed
- Authentik against a host-native 389-DS runs through without manual steps:
  - `mem_authentik_server` 512m -> 1536m. The server needs ~700 MiB and the bootstrap's `docker exec` Django shell
    shares its cgroup; at 512m it was OOM-killed (`503 authentik starting`, bootstrap aborted).
  - The Traefik routers `authentik` and `authentik-outpost` now carry an explicit `.service=` label. Without it
    Traefik refused both ("cannot be linked automatically with multiple Services").
  - LDAP property mappings are chosen exactly (`authentik_ldap_user_mappings`, default `openldap-uid`, `openldap-cn`,
    `default-mail`, `default-dn-path`) instead of "everything with ldap in `managed`" (`ms-samaccountname` yields
    `username None` on 389-DS). The bootstrap creates the group mapping (`name` = `cn`) itself, because authentik
    ships none and `sync_groups` needs one.
  - The landing proxy provider uses `services.landing.domain` (fallback: the drayve domain) as external host; an
    existing provider with another host is corrected. Before, `dash.<domain>` got a 404 from the outpost.
  - With `auth.provider: authentik` Grafana is no longer behind the forwardAuth middleware (no proxy provider exists
    for its host, so it answered 404); login is OIDC only.
  - The bootstrap sets `authentik_host` of the embedded outpost to `https://auth.<domain>`; unset, forwardAuth
    redirected to `http://localhost/application/o/authorize/`.
  - The dead `POST /sources/ldap/{pk}/sync/` (404 in authentik 2026.8) is gone; authentik syncs when the source is
    saved, the bootstrap logs that instead of a misleading "may already be running".

### Added
- `auth.admin_group` (required with `auth.provider: authentik`): only members of this group (name = cn of the synced
  LDAP group) may use Landing, Traefik dashboard, whoami and Grafana. The bootstrap binds each of these applications to
  a group policy on it (idempotent; waits for the LDAP sync to deliver the group, creates it locally when there is no
  LDAP source). Before, every authenticated account got through. An empty value is rejected by `validate-stack.py`,
  the deploy preflight and the bootstrap (no default allow). Grafana: role Admin for members, no role = no access
  (`ROLE_ATTRIBUTE_STRICT`); it was Viewer for everybody and Admin for the non-existing group `authentik Admins`.
- The Grafana OAuth2 provider gets the built-in scope mappings openid, email, profile (an existing provider is
  corrected). Without them the userinfo carried no `groups` claim, so no role could be derived from group membership.
- Application lookups in the bootstrap use `superuser_full_list=true`: once an application is bound to a group, the
  plain list hides it from the API user and the POST failed with 400.
- LDAP source parameters as role variables / `auth.ldap.*` keys: `user_dn`, `group_dn`, `user_filter`,
  `group_filter`, `uniqueness_field`, `group_membership_field`, `user_mappings`, `group_name_attr`, `tls_ca_name`
  (and `start_tls` in the schema). Defaults fit a 389-DS: `ou=people` / `ou=groups`, user filter
  `(|(objectClass=inetOrgPerson)(objectClass=nsOrgPerson))` (389-DS native nsPerson accounts were missed before),
  `entryUUID`, `member`. `tls_ca_name` names a certificate keypair in Authentik; set = the LDAP server certificate is
  verified, empty (default) = not verified.

### Changed
- Authentik pin 2026.8.5 -> 2026.8.6.

## [0.11.5] - 2026-11-24

### Fixed
- Traefik logrotate `postrotate` no longer uses `docker kill --signal=USR1`. Every `docker kill` marks the
  container as manually stopped, which silently disables `restart: unless-stopped` (no restart after reboot or
  crash). It now sends the signal inside the container with `docker exec <name> sh -c 'kill -USR1 1'`.

## [0.11.4] - 2026-11-18

### Fixed
- DOCKER-USER firewall baseline (`docker-user-fw.sh`) now also filters IPv6 via `ip6tables` with the same allow
  list. The IPv6 chain is set up only when `ip6tables` is available and the `DOCKER-USER` chain exists or can be
  created; otherwise it is skipped silently. Docker publishes ports on `[::]` as well, which stayed unfiltered.
- `ansible/playbooks/host-update.yml` and `ansible/tasks/rebuild_verify_mockforge.yml` wait for the dpkg lock and
  refresh the package index like the role tasks since 0.11.3 (`lock_timeout`, `update_cache`, `until`/`retries`).
- `make lint` uses `ansible-lint` from `PATH` when no `.venv` exists instead of failing with exit 127.
- `release-gate-single.yml` passes the ref name to `scripts/upgrade-from-tag.sh`, so a run on a tag ref takes the
  highest tag below it as upgrade baseline (as the matrix gate does) instead of the tag itself.

## [0.11.3] - 2026-11-16

### Fixed
- All apt install tasks in `ansible/roles/` wait for the dpkg lock instead of failing after 60 s: `lock_timeout` from
  the new variable `drayve_apt_lock_timeout` (default `600`), plus `until`/`retries: 3`/`delay: 10`. On fresh hosts
  `apt-daily-upgrade.timer` can hold the lock for minutes shortly after boot; the release gate failed on it in
  `authelia` (`Install sqlite3 CLI`).
- The same tasks refresh the package index (`update_cache: true`) on every attempt. The previous `cache_valid_time`
  had no effect without `update_cache`, so a stale index could request package versions that the mirror no longer
  serves (404 for `apache2-utils` from security.ubuntu.com in `backup-kedge`).

## [0.11.2] - 2026-11-15

### Changed
- Traefik `v3.7.16` -> `v3.7.19` (includes security fixes from v3.7.17 and v3.7.18; built with Go 1.27, lego
  v5.6.0). v3.7.18 rejects BasicAuth passwords longer than 1024 bytes with 401; the `basic` auth stack is unaffected
  unless a user has such a password. Upstream migration notes: https://doc.traefik.io/traefik/v3.7/migrate/v3/
- CrowdSec `v1.8.1` -> `v1.8.2` (bot detection and WAF additions, performance work, bug fixes; no configuration
  change needed for drayve). The CrowdSec bouncer plugin stays at `v1.8.1`.

## [0.11.1] - 2026-11-06

### Fixed
- traefik role: the CrowdSec bouncer middleware is rendered with `updateMaxFailure` from the new variable
  `crowdsec_update_max_failure` (default `-1`). The plugin default `0` answers every request with 403 as soon as one
  stream update against the LAPI fails (crowdsec-bouncer-traefik-plugin v1.8.1, `bouncer.go`). On a real host a ~70 s
  LAPI outage during a deploy made the bouncer 403 all traffic; CrowdSec then read its own 403s in the Traefik log as
  `http-generic-403-bf` and banned a neighbouring host, and the ban kept extending itself for ~7 h. With `-1` the
  bouncer never blocks on update failures: new decisions are not fetched during the outage, cached decisions keep
  applying. Set `crowdsec_update_max_failure: 0` (or `n`) per host to restore fail-closed. The bouncer watchdog stays
  (it also covers the hold mode where the stream hangs). Traefik is recreated when the bouncer middleware changes
  (the plugin reads its settings only at start), so the new value takes effect on existing hosts with the deploy.

## [0.11.0] - 2026-11-05

### Added
- Release gate: Molecule scenario `upgrade` converges the previous release tag (`DRAYVE_UPGRADE_FROM`, default: the
  release before the current tag), then the working tree, then checks idempotence and that replaced services are gone.
- authelia: `auth.session_inactivity`, `auth.session_expiration` and `auth.session_remember_me` set the matching top-level
  `session:` keys of the Authelia configuration. `session_remember_me: -1` (unquoted integer) disables "remember me";
  the string `"-1"` is rejected by `make validate` and the preflight. Not set: output unchanged.
- `playbooks/rebuild.yml` and `make rebuild NAME=<site>`: rebuild a host on a fresh box from a kedge backup. Chains the
  unchanged `provision.yml`, a `kedge restore` stage (stack stopped first, never `--force-live`, restore-only
  environment, no backup cron on the new box) and a basic verify (no restarting/unhealthy containers, Traefik answers on
  443, DOCKER-USER ends in DROP). Site-specific checks, e.g. a data comparison, plug in via `rebuild_verify_tasks`. See
  `docs/rebuild.md`.
- docker role: DOCKER-USER firewall baseline (default DROP). Docker-published ports bypass UFW; the role now rebuilds the
  `DOCKER-USER` chain (systemd unit `drayve-docker-user-fw`, re-applied when Docker restarts). Replies, container
  traffic and the ports in `docker_firewall_allowed_ports` (default: `ufw_allowed_ports`) pass, everything else from
  outside is dropped. Opt out with `docker_firewall_enabled: false`.
- `ansible/tasks/rebuild_verify_mockforge.yml` (+ `scripts/rebuild-tree-compare.sh`): bundled `rebuild_verify_tasks` hook
  that compares a restored volume against a seeded mockforge tree (sha256, file count) for rebuild drills with synthetic
  data.

### Fixed
- `rebuild.yml`: the restore stage failed on a live run (`'ansible_managed' is undefined` in the restore environment file;
  `last(15)` in the restore summary).

### Changed
- **Upgrade note:** a port published by a compose override that is not in `ufw_allowed_ports` is no longer reachable from
  outside after the next provision. Add it to `ufw_allowed_ports` or `docker_firewall_allowed_ports`.

## [0.10.2] - 2026-11-02

### Fixed
- Upgrade from Promtail (<= v0.9.3) to Alloy (>= v0.10.0) no longer aborts with `no such service: alloy`. The monitoring
  role's "Force-recreate Alloy on config change" task ran before the deploy role re-rendered `docker-compose.yml`, so on
  an upgrade the old compose file had no `alloy` service. The recreate now only runs if the existing compose file
  already defines `alloy`; the deploy role's full `up -d` creates it otherwise.

## [0.10.1] - 2026-11-01

### Fixed
- authentik bootstrap: wait (up to 300 s) for the built-in LDAP user property mappings before creating the
  LDAP source. authentik creates them asynchronously via blueprints, so a fresh install could hit HTTP 400
  (`'users property mappings' cannot be empty`) on `POST /sources/ldap/`. After the timeout the bootstrap now fails with
  a clear error instead of sending an empty user mapping list. An empty group mapping list is accepted (warning only).

## [0.10.0] - 2026-11-01

### Changed
- **BREAKING:** The log collector Promtail (deprecated upstream, no more fixes) is replaced by Grafana Alloy
  `grafana/alloy:v1.21.3`. Container name and compose service are now `alloy`; image variables `alloy_image` and
  `mem_alloy` replace `promtail_image` and `mem_promtail`; the monitoring flag `monitoring_promtail` is now
  `monitoring_alloy`. Loki labels stay exactly as they were (`container`, `service`, `host` if set), so Grafana queries
  and dashboards need no change.
  **Upgrade notes:**
  - Site key: `monitoring_promtail_extra_scrape_configs` (raw Promtail scrape configs) is gone and **stops the deploy**
    with an assert while it is still set. Replace it with `monitoring_extra_log_files`, a list of
    `{job: <name>, path: <absolute path below /var/log>}`; `job` becomes the Loki label `job`. Example:
    `- job: kedge` / `path: /var/log/kedge.log` replaces the former `kedge` scrape config.
  - Alloy keeps its read positions in the new named volume `alloy_data` (`/var/lib/alloy/data`). The first start
    has no positions: right after the upgrade a short gap or a few duplicate lines are possible, once.
  - The old `promtail` container is removed by the deploy (`docker compose up -d --remove-orphans`); the old config
    directory `monitoring/promtail/` on the host stays as an unused leftover and can be deleted by hand.
- **BREAKING:** authentik is raised from `2025.10.4` to `2026.8.5` in one step (`authentik_image`, compose
  fallbacks, Molecule scenarios). Fresh installs jump directly. **Existing installations must not jump:**
  upgrade one stage at a time, `2025.12.6` -> `2026.2.7` -> `2026.5.8` -> `2026.8.5`, starting each stage until
  all migrations have finished, with a database backup beforehand. Avoid `2026.8.0` to `2026.8.2`.
- authentik server and worker now mount a new volume `authentik_data` at `/data` and set `shm_size: 512mb`.
- The bootstrap creates the Grafana OAuth2 provider with explicit `grant_types`
  (`authorization_code`, `refresh_token`); without them authentik 2026.x answers the login with
  `invalid_request`. Existing providers stay open for all grant types through the upstream migration.

## [0.9.3] - 2026-10-30

### Added
- Authelia: daily prune of the sign-in log. `/etc/cron.d/drayve-authelia-retention` runs
  `/usr/local/sbin/drayve-authelia-retention`, which deletes `authentication_logs` rows older than
  `authelia_auth_log_retention_days` (default `14`) from `db.sqlite3` and logs the deleted count to
  `/var/log/drayve-authelia-retention.log`. Installs the `sqlite3` package on `auth.provider: authelia` hosts.
  Authelia 4.39 has no retention option of its own.

### Fixed
- `.githooks/pre-push` no longer passes git's `GIT_DIR`/`GIT_INDEX_FILE`/... to `make test`; before, tests with throwaway repos failed in the hook and committed `init` into the pushed branch. The git helper in `tests/python/test_deploy_version_file.py` ignores them too.

### Changed
- Traefik `v3.6.25` -> `v3.7.16`; CrowdSec bouncer plugin `v1.5.1` -> `v1.8.1`.
  **Upgrade notes (Traefik 3.7, upstream release notes):** `CONNECT` requests now get `501`;
  rootless targets get `400`; no h2c upgrade to the backend any more. No config migration is
  required for the Docker/file providers drayve uses. Plugin: only `BanHTMLFilePath`/`CaptchaHTMLFilePath`
  were deprecated (renamed `BanFilePath`/`CaptchaFilePath`), drayve uses neither; the plugin's own CI
  runs against `traefik:v3.7.13`. The plugin is downloaded at Traefik start (needs outbound access to plugins.traefik.io).
- Monitoring images raised (no config migration required per upstream release notes):
  Prometheus `v3.4.0` -> `v3.15.1`, Loki `3.3.2` -> `3.7.9`, node-exporter `v1.10.2` -> `v1.12.1`.
- Loki: the image has no shell since 3.5.8 (nothing in drayve execs into it or uses a shell healthcheck).
- Promtail `3.3.2` -> `3.6.11`. **Promtail is EOL upstream (3.6 is the last line);** replacement (Alloy) is not part of this change.
- cAdvisor `0.56.2` -> `0.60.6`. **Metric change since 0.57:** `container_start_time_seconds` semantics changed;
  check dashboards/alerts using it (e.g. `config/grafana` `containers.json`).

## [0.9.2] - 2026-10-28

### Added
- `deploy.yml` writes `/opt/drayve/VERSION` (mode 0644) as its last step:
  `drayve=<deploy_ref> (<commit>)`, `site=<name> <commit>[ dirty]`,
  `kedge=<version|none|not-installed>`, `deployed=<ISO-8601>`, `from=<control host>`.
  Repeated identical deploys keep `deployed=`/`from=` unchanged, so the run reports no change.

### Fixed
- The landing page footer showed a hard-coded `0.1.0` (the stack.yaml schema
  version). It now shows the version from `deploy_ref`, `dev` if none is given.
- **Bouncer watchdog no longer restarts a Traefik container that was just
  (re)created.** The timer starts in the traefik role, before the stack exists,
  so its restart tick (marker + 60 s) could land exactly while the deploy role ran
  `docker compose up -d --force-recreate traefik`. The race left the new container
  without a network and the next `compose up` recreated it (molecule `integration`
  idempotence failure in the v0.9.1 gate, earlier `backup` in v0.8.12). The watchdog
  now skips the restart and resets its marker while Traefik is `created`/`restarting`
  or has run for less than the threshold.

## [0.9.1] - 2026-10-28

### Fixed
- **Bouncer watchdog probes this host's Traefik, not whatever the public DNS
  name points to.** The probe used `bouncer_watchdog_check_url` over public DNS;
  if `drayve_domain` resolves to another server, the watchdog saw a foreign
  healthy site (missing a dead local Traefik) or a foreign outage (restarting a
  healthy local Traefik in a loop). The probe now pins the host via
  `curl --resolve <host>:<port>:<ip>` (SNI and Host routing unchanged). New
  role variable `bouncer_watchdog_resolve_ip`, default `127.0.0.1`; set to `""`
  for the previous behaviour.
- **Watchdog probe host is now the landing domain.** Pinned to loopback, a
  `drayve_domain` that this Traefik has no router for (apex owned by another
  site, landing on `services.landing.domain`) returns 404 and would cause a
  restart loop. `bouncer_watchdog_check_url` now defaults to
  `services.landing.domain` / `landing_domain`, falling back to `drayve_domain`.
  With the landing disabled and no app on the apex, set the URL explicitly.
- **Watchdog counts HTTP 401 as healthy.** The landing router carries Basic-Auth
  (`auth@file`), so the unauthenticated probe gets 401. The CrowdSec bouncer is a
  global entrypoint middleware that runs before it, hence 401 shows Traefik is up
  and the bouncer let the request through. 403 and timeouts still count as failure.

## [0.9.0] - 2026-10-20

### Changed
- **Breaking: no shipped defaults that point at the maintainer's infrastructure.**
  A missing value now stops the run early with a clear message instead of
  falling back to a private endpoint. Set these explicitly:
   - `backup_kedge_openbao_base_url` — previously defaulted to the maintainer's
     OpenBao server. Now empty; required when `backup_kedge_use_openbao` is
     true (the backup role asserts it). Include `/v1`, e.g. `https://bao.example.com/v1`.
   - `grafana_alert_slack_username` — new variable for the Slack bot display
     name, default `drayve` (was hard-coded to the maintainer's bot name).
     Set it to keep a previous name.
   - `scripts/notify-ci-failure.sh` — `SLACK_CHANNEL` is now required (no
     built-in channel; the script exits non-zero without it), and the message
     text is neutral (`CI failed on main: ...`). The workflow passes it from the
     repo variable `SLACK_CHANNEL`; set that variable where the workflow runs.
- **Breaking: the retired alert webhook contact point is gone.** The monitoring
  role no longer deploys the webhook contact point and its routing policy; alert
  delivery is Slack and/or SMTP only. The `.env` loses the empty webhook line,
  which can recreate the Grafana container once on the first deploy.
- `mem_loki` default raised from `512m` to `1g` (Loki was OOM-killed by a query
  over long log lines).
- `make provision` asks for confirmation like `make burn` (`CONFIRM=y` skips it).
- Git hooks are opt-in: `make setup` no longer installs them, run `make hooks`.

### Added
- `monitoring_loki_max_entries_limit_per_query` and `monitoring_loki_max_query_series`
  render into Loki `limits_config`. Defaults are the Loki 3.3.2 upstream defaults
  (5000 / 500), so behaviour does not change unless you set them.
- `grafana_health_allowlist` (default `[]`): list of IPs/CIDRs that may call Grafana
  `/api/health` without `auth@file`, through an extra Traefik router for the exact path
  with an `ipAllowList` middleware. Empty renders nothing.
- Docs: Blackbox probes of Authelia-protected pages need `Accept: text/html` (Authelia
  answers `401` instead of `302` without it); behaviour when Authelia is unavailable
  (fail-closed by design, also for `authelia_remote`).

### Fixed
- **`.env` tasks no longer report `changed` on every deploy when an `env.override`
  exists.** The role used to template `.env` without the override block and then
  append it with `blockinfile`, so both tasks changed on every run and the
  idempotence check never converged. The override is now resolved first and
  rendered into `.env` by `env.j2` in a single task. The block keeps its
  `# BEGIN/END USER APP SECRETS (from env.override)` markers, so existing hosts
  see no diff on upgrade.
- Grafana no longer logs "Failed to read plugin provisioning files" at every start: the
  monitoring role now creates `monitoring/grafana/provisioning/plugins`.
- `make test-unit` fails when a bats test fails or bats is missing (it used to
  report success); CI runs the bats suite, and the lint and syntax-check steps
  fail on `ansible-lint` and playbook syntax errors.
- `make status`, `make bans` and `make unban` exit non-zero when SSH fails.
- Internal host names and tracker IDs removed from comments, docs and tests.

## [0.8.13] - 2026-10-13

### Added
- **Per-host CrowdSec whitelist expressions.** `security.crowdsec_whitelist_expressions`
  renders `whitelist.expression` next to the IP list into `crowdsec/whitelist.yaml`
  (mounted also when only expressions are set; output for IP-only hosts is
  unchanged). With Traefik's common log format the event has the router name,
  method, path and status but no host name, so expressions pin the router name;
  `docs/configuration.md` has a narrow Nextcloud `user_status` example (anchored
  path, GET only, status 200/404). Entries must be non-empty single-line strings
  (schema), and a changed whitelist file is compiled with `crowdsec -t` in a
  throw-away container of the stack's CrowdSec image before it replaces the live
  one: a broken expression aborts the run instead of putting CrowdSec into a
  restart loop. Functional test: `tests/crowdsec/test-whitelist-expression.sh`.
- **Deploy role explains why Compose recreates a container.** Right before
  `docker compose up` the role captures the desired config hash per service,
  the existing containers (config-hash label, image ID, state, networks) and the
  local service image IDs; printed only when `up` created or recreated
  something. Read-only, never changed, no variables or full config in the log.

## [0.8.12] - 2026-10-13

### Added
- **Authelia access rules and a file user backend from `stack.yaml`.**
  `auth.access_control.default_policy` and `auth.access_control.rules`
  (`groups` become `subject: group:<name>`; `resources` and `networks` pass
  through) render into Authelia's `access_control`. With `auth.lldap: false`,
  `auth.users` plus `authelia_user_password_hashes` in the host secrets render
  `authelia/users/users_database.yml` (mode 0600, the directory is mounted
  read-only into the container only when lldap is off; Authelia may not write it back, password
  change and reset are disabled). A missing user or hash aborts the run before
  anything is written. Without the new keys the lldap-mode output is
  unchanged. See `examples/stack-authelia-file.yaml`.
- **`auth.provider: authelia_remote`** for a host without its own Authelia:
  Traefik's `auth@file` forwardAuth middleware points at
  `auth.remote.forward_auth_url`; no `authelia`/`lldap` container and no
  Authelia secrets on that host. `auth.remote.forward_auth_url` and
  `auth.remote.portal_url` are required (`forward_auth_url` must be a plain
  `https://` URL). Examples: `examples/stack-authelia-remote.yaml`,
  `examples/stack-authelia-two-hosts.yaml`.
- **`auth.cookie_domain` and `auth.portal_url`** feed Authelia's
  `session.cookies[]` (defaults: `drayve_domain` and `https://auth.<domain>`).
  The portal host must equal the cookie domain or lie under it, and must use
  `https://`; otherwise the run aborts.
- **`authelia_reset_db_on_key_change`** (default `false`) and
  **`grafana_oauth_tls_skip_verify`** (default `false`, tests only), see below.
- **Built-in `claims_policies.grafana`** (ID token claims `email`, `name`,
  `groups`, `preferred_username`), merged under `auth.claims_policies`; a
  policy of the same name in `stack.yaml` wins.
- **`crowdsec_image`, `landing_image`** in `group_vars/all/vars.yml`
  (CrowdSec and the landing-page nginx were hard-coded in the compose
  template). `lldap_image` now has a default there as well.
- **`security.trusted_proxies`** (list of IPv4/IPv6 addresses or networks,
  default empty): extra entries for Traefik's `forwardedHeaders.trustedIPs`,
  added to the always-present `172.16.0.0/12`. With `auth.provider:
  authelia_remote` the Authelia host must list the public IP of the other host
  here (as `/32`); without it Traefik drops the `X-Forwarded-*` headers of the
  forward-auth call and Authelia answers 400 (measured on two test servers,
  2026-10-12). `make validate` and the deploy preflight reject `0.0.0.0/0`,
  `::/0` (any prefix length 0), values that are not addresses or networks, and
  a string instead of a list. `forwardedHeaders.insecure` is not reachable
  from `stack.yaml`. See `docs/configuration.md`, "One Authelia for two hosts",
  and `examples/stack-authelia-two-hosts.yaml`.
- **New CI scenario `molecule/authelia-file/`** (`make test-authelia-file`,
  part of the tag-push release gate, a full run takes about 20 minutes): signs in through Authelia
  without a browser (redirect to the portal, first factor, TOTP, group access
  rules), checks the Grafana OIDC sign-in with the shipped client, and what
  redeploys do (unchanged run, TOTP survives a config change, a new user,
  a rotated client secret, `--tags secrets,deploy`). Tests and workflows only.

### Changed
- **Behaviour change, `consumer.mk`:** `PROD_SNAPSHOT` no longer defaults to a
  fixed path; the default is empty. With it empty, `pre-snapshot` prints
  `PROD_SNAPSHOT not set` and continues without a snapshot (exit 0).
  Consumers that relied on the old default must now set `PROD_SNAPSHOT`
  themselves (a command called as `<cmd> <host> --reason <text>`; it may
  contain its own arguments). `SKIP_SNAPSHOT=1` behaves as before.
- **Grafana's Authelia OIDC back channel goes through Traefik over HTTPS.**
  `AUTH_URL`, `TOKEN_URL`, `API_URL` and the sign-out URL now all use
  `auth.portal_url` (default `https://auth.<domain>`) instead of
  `http://authelia:9091`. Traefik carries the portal host as a network alias
  in the default network, so the name resolves inside the compose network.
  The alias exists only with `auth.provider: authelia` and Grafana deployed.
- **Images pinned to exact versions** (no floating tags left): Authelia
  `4.39` -> `4.39.28`, lldap `stable` -> `v0.6.3`, Grafana `12.3.6` ->
  `12.4.12` (the hold on 12.3.6 is lifted; login via Authelia measured with
  12.4.12 on 2026-10-12), Traefik `v3.6` -> `v3.6.25`, CrowdSec `latest` ->
  `v1.8.1`, landing-page nginx `alpine` -> `1.31.6-alpine`, Authentik's
  Postgres `16-alpine` -> `16.15-alpine` and Redis `7-alpine` ->
  `7.4.11-alpine`. The new tags are what the old floating tags pointed to on
  2026-10-12. A guard test (`tests/python/test_pinned_images.py`) fails on any
  floating image reference; `docs/configuration.md` describes how to bump.
- **The Authelia database is no longer deleted on a configuration change**
  (see Fixed). The guard against tag-scoped runs now recommends
  `--tags secrets,auth` (`--tags secrets,authelia` ran no Authelia task).
- **docs:** the OIDC client hash is Argon2id, not PBKDF2 as documented before.

### Fixed
- **Fail-closed validation of `auth.access_control`, `auth.users` and `auth.remote`** (external review of v0.8.12, F1/F2/F3/F5/F6/F7, N1-N4, N6). `make validate` and the playbook preflight (same code: `ansible/playbooks/filter_plugins/drayve_auth.py`) now abort on a string where a list is expected (it was rendered character by character, e.g. `resources: "^/public"` became a bypass for the whole domain), unknown policies, a missing `default_policy` next to rules, rule groups that no user has (file backend), a `forward_auth_url` that is the portal root or `/api/health` (answers 200, lets everything through), a non-`https` `remote.portal_url`, template syntax in names, duplicate user names ignoring case and unknown `auth.users[]` keys. Plain-text passwords in `authelia_user_password_hashes` (not `$argon2...`) abort the file-backend check; the message names the user, never the value. Warnings: `bypass` on a wildcard domain without `groups`/`resources`, `*.x` without `x` in the same rule, unanchored `bypass` regex in `resources` (use `^/public/`), forward-auth host outside the portal domain. The Authelia template now renders `policy` JSON-quoted, so a value with a newline cannot add a rule. Limit: Ansible evaluates `{{ }}` in extra vars before any task sees it, so raw template syntax in a name is caught by `make validate` only.
- **A client-sent `Remote_User` (underscore) reached the backend next to the
  real `Remote-User`** (also `Remote_Groups`, `Remote_Email`, `Remote_Name`;
  measured behind `auth@file`, backends that treat `_` and `-` alike read the
  forged one). The `auth` middleware of `authelia` and `authelia_remote` is now
  a chain: the four underscore headers are removed from the request, then
  forwardAuth runs. Router labels (`auth@file`) are unchanged; the forwardAuth
  middleware is now named `auth-forward` in `auth-authelia.yml`. The hyphen
  headers set by Authelia are not touched. Other providers are not changed.
- **Grafana sign-in through Authelia OIDC failed on a fresh host out of the
  box** ("Failed to get token from provider"). Fixed by the combination of:
  the HTTPS back channel through Traefik (Authelia 4.39 derives the issuer
  from the request and rejects plain HTTP without `X-Forwarded-Proto:
  https`); a `claims_policy` on the default Grafana client (without it the ID
  token carries no `groups`, so `lldap_admin` members became Viewer).
- **A changed `configuration.yml` deleted the Authelia database**, and with it
  every TOTP/2FA registration and session. The database is now kept. Only a
  changed `storage_encryption_key` (detected by a sha256 marker next to the
  database, never the key itself) aborts the deploy; set
  `authelia_reset_db_on_key_change: true` to delete the database on purpose.
  An empty rendered key never counts as a change.
- **A rotated OIDC client secret broke the login.** The hash was generated
  only when its file did not exist, while the plain secret reaches the client
  on every run. A sha256 checksum of the plain secret now sits next to the
  hash; the hash is regenerated when the checksum differs or is missing.
  Rotation works with a normal deploy.
- **`--tags secrets,deploy` rendered `AUTHELIA_OIDC_<ID>_SECRET` empty** in
  `.env` (Grafana lost its client secret). Client list and plain secrets are
  now resolved in `roles/deploy` as well. A configured client without a
  secret aborts before `.env` is written (message names the client id only).
- **A custom `auth.oidc_clients` list without `id: grafana` locked everyone
  out of Grafana** (the list replaces the default, Grafana has the login form
  off). Validation and the playbook preflight now abort with a copyable client
  example; an own `grafana` client without `claims_policy` only warns.
- **First deploy with lldap crash-looped Authelia** (LDAP code 49): the bind
  user did not exist yet when Authelia started. The deploy now starts lldap
  first, waits until it is healthy, verifies the admin password, creates the
  bind user, and only then runs the full `docker compose up`.
- **A changed Authelia users file (file backend) did not reach the running
  container**, so a removed user, a dropped group or a new hash kept the old
  behaviour until the container was recreated for another reason: the file was
  bind-mounted as a single file and the deploy replaces it by rename. The
  directory `authelia/users` is now mounted instead, and a changed users file
  recreates Authelia like a changed `configuration.yml` does (once per run, not
  twice when `docker compose up` already recreated it). Recreating drops all
  signed-in sessions (in-memory session store). A run with `--tags secrets,auth`
  writes the files but does not recreate the container; it now prints a notice.
- **Misspelled keys in access rules aborted instead of being ignored.**
  `auth.access_control` accepts only `default_policy` and `rules`, a rule only
  `domain`, `policy`, `groups`, `resources` and `networks`, and `auth.remote`
  only `forward_auth_url` and `portal_url`. Anything else was silently dropped
  when rendering: `resource` instead of `resources` gave a `bypass` for the
  whole domain, `group` instead of `groups` a rule for every user. The schema
  is closed for these objects too.
- **`security.trusted_proxies` rejects entries that trust almost everyone:**
  IPv4-mapped IPv6 (`::ffff:0:0/96` and anything inside it; Traefik applies it
  to every IPv4 client, write the address as IPv4), IPv4 networks shorter than
  `/8` and IPv6 networks shorter than `/16`.
- **`security` or `auth` that is not a mapping** (`security: foo`, `auth: []`)
  aborts `make validate` and the preflight instead of being treated as empty.
- **A client-sent `Remote-Name` (hyphen) reached the backend unchanged.**
  `Remote-Name` is now in the `authResponseHeaders` of `auth@file`, so Traefik
  replaces it with Authelia's value or removes it.

### Upgrade notes
- **A `stack.yaml` that was accepted with a misspelled key in
  `auth.access_control`, a rule or `auth.remote` now fails `make validate` and
  the deploy preflight, naming the key.** Fix the key; the previous result
  was a rule that matched more than written.
- **File backend (`auth.lldap: false`) on a host deployed with the single-file
  layout:** the first deploy creates `authelia/users/`, moves the users file
  there, deletes the old `authelia/users_database.yml` (it holds the password
  hashes) and recreates Authelia once; everybody is signed out once.
- **No new required variable.** Existing `stack.yaml` files run without
  changes; all new keys (`auth.access_control`, `auth.users`,
  `auth.cookie_domain`, `auth.portal_url`, `auth.remote.*`) are optional, and
  without them the rendered Authelia access control and session settings are
  unchanged. The one exception: with `auth.provider: authelia`, Grafana
  deployed and an own `auth.oidc_clients` list, the list must contain
  `id: grafana`, otherwise the run now aborts (see Fixed).
- **First deploy after the upgrade, `auth.provider: authelia`:**
  - Authelia's `configuration.yml` changes once (the built-in
    `claims_policies.grafana` and its reference from the Grafana client; the
    client hashes below) and the Authelia container is recreated, also
    because of the image change.
  - Each OIDC client hash is regenerated once, because no checksum file
    exists yet. The checksum files `<authelia data dir>/.oidc_<id>_secret.sha256`
    are created (mode 0600), and `<authelia data dir>/.storage_encryption_key.sha256`
    is written next to the existing database, which is kept.
  - With Grafana deployed, the Traefik container is recreated once (it gets the
    network alias for the portal host), together with the image change to
    `v3.6.25`.
- **Grafana now reaches Authelia over HTTPS through Traefik.** The certificate
  for `auth.portal_url` must be valid for Grafana, otherwise the token
  exchange fails. Test environments without a valid certificate can set
  `grafana_oauth_tls_skip_verify: true`; do not use it in production.
- **Image changes recreate containers** (Authelia, lldap, Grafana, Traefik,
  CrowdSec, landing page, and Authentik's Postgres and Redis where they run),
  so these services are briefly unavailable during the first deploy.
  Grafana moves from 12.3.6 to 12.4.12 (minor version). Postgres and Redis
  stay inside their major line. Sites that set an image variable themselves
  (`grafana_image`, `authelia_image`, `traefik_image`, ...) keep their value.
- **`security.trusted_proxies` takes effect with a Traefik restart** (static
  configuration; the deploy recreates the container when the file changes), so
  the Authelia host of a two-host setup is briefly unavailable once.
- **Behaviour change:** a changed Authelia `storage_encryption_key` now aborts
  the deploy instead of silently deleting the database. Restore the old key,
  or set `authelia_reset_db_on_key_change: true` for one deploy and accept
  that all TOTP/2FA registrations are lost.
- **`auth.access_control.default_policy` is now required as soon as `auth.access_control.rules` are set.** A request that matches no rule used to fall back to a silent `one_factor`, which turned every rule that failed to match (typo in a group, wildcard without the bare domain) into a 2FA downgrade. Add `default_policy: deny` (recommended). Without `rules` nothing changes. Also stricter now: `rules[].groups`/`resources`/`networks` and `auth.users[].groups` must be lists (not strings), policies must be exactly `deny|one_factor|two_factor|bypass`, every rule group must exist in `auth.users` (file backend), user names are unique ignoring case, `auth.users[]` accepts only `name|displayname|email|groups` (remove a user from the list instead of `disabled`), `auth.remote.forward_auth_url` must end in `/api/authz/forward-auth`.

## [0.8.11] - 2026-10-08

### Added
- `backup_kedge_system_paths` (default empty), rendered as kedge's
  `SYSTEM_PATHS` in `/root/.kedge.env` when non-empty. Before, a site setting
  it had the value silently ignored, and a role run removed a hand-written
  `SYSTEM_PATHS` line from the host.

### Changed
- **Sites:** `backup_kedge_system_paths_exclude` is NOT a drayve variable; the
  exclude list is `backup_kedge_exclude_paths` (kedge `SYSTEM_PATHS_EXCLUDE`).
  With `backup_target: kedge`, the backup role now aborts early with a clear
  message if the old name is defined (even empty), instead of ignoring it.
  Rename it in your site config.
- **The deploy role prints the stderr of `docker compose up`** (new task
  "Show docker compose up output", only when the step reports a change), so a
  surprise recreate such as `traefik` in an idempotence run can be explained
  from the log.

### Fixed
- **authentik bootstrap no longer races the default flows.** The script waited
  only for `/-/health/ready/`, but authentik creates the default flows
  asynchronously via blueprints. A single early lookup could return no
  authorization flow and the script then sent `POST /providers/proxy/` with
  `authorization_flow: None` (HTTP error, converge failed). `bootstrap.py.j2`
  now polls (300 s limit, 5 s interval) until the authorization flow and the
  invalidation flow exist, falls back to explicit consent only after implicit
  consent has been missing for 60 s, and fails with a clear message naming the
  missing flow instead of creating a provider with an empty flow. No extra wait
  when the flows are already there.
- **First rollout rebuilt the CrowdSec container twice.** `config.yaml.local`
  is newly created on the first run, `docker compose up` creates `crowdsec`
  anyway, and the unconditional "Force-recreate CrowdSec" task then rebuilt it
  a second time (about 30 s of HTTP 403 on all services, since Traefik waits
  for CrowdSec to be healthy). The force-recreate is now skipped when
  `compose up` created or recreated `crowdsec` in the same run. Unchanged: a
  whitelist/config change with CrowdSec untouched by `compose up` still
  recreates it.

## [0.8.10] - 2026-10-08

### Fixed
- **`make lint` reported "Lint passed" even when ansible-lint failed.** The
  target piped ansible-lint through `grep`/`sed` without `pipefail`, so the
  exit status was always that of `sed`. It now fails when ansible-lint does.
- **ansible-lint failures in `roles/backup/tasks/kedge_version_hint.yml`**
  (`name[casing]` twice, `command-instead-of-module`), which made the
  `Test & Lint` workflow fail for `v0.8.9`. No change in behaviour.
- **`make help` in a site repo printed file paths instead of target names.**
  With more than one makefile in `MAKEFILE_LIST`, `grep` prefixed each line
  with the file name and the target column was lost; `consumer.mk` now uses
  `grep -h`. The test for `backup-deploy` in `make help` only passed because
  the checkout path happened to contain the string.

## [0.8.9] - 2026-10-08

### Added
- **`make backup-deploy` in `ansible/consumer.mk`** runs `playbooks/backup.yml`
  for a host (same arguments as `deploy-prod`, `CONFIRM=y` skips the prompt,
  `EXTRA_ANSIBLE_VARS="--check --diff"` for a dry run, no pre-snapshot). The
  deploy playbook does not run the backup role, so this is the way to move
  kedge to the version a release pins.
- **`deploy.yml` hints when kedge on the host is stale.** At the end of the
  deploy a read-only check (`roles/backup/tasks/kedge_version_hint.yml`)
  compares the host's kedge checkout with `backup_kedge_version` (site
  overrides respected) and points to `make backup-deploy` on a mismatch or a
  missing checkout. Only for hosts with backup enabled and target `kedge`;
  never fails the deploy and changes nothing on the host.

## [0.8.8] - 2026-10-07

### Fixed
- **Release-gate matrix workflow could not check out the repository.** The
  matrix value (a space-separated scenario list) went unquoted into the work
  directory, so `git clone` aborted before any scenario ran. `v0.8.7` was
  therefore tagged without a passed gate. No change to roles or templates.

## [0.8.7] - 2026-10-07

### Fixed
- **Role metadata of `host-base-update` states Apache-2.0**, matching `LICENSE`
  (was `MIT` in `meta/main.yml`).
- **Legacy backup script excludes transient SQLite rollback journals**
  (`--exclude '*.db-journal'` on the per-volume `restic backup`). CrowdSec's
  `crowdsec.db-journal` appears and vanishes during the live volume backup;
  restic then exits 3 (snapshot incomplete) and `set -e` failed the run
  (Molecule scenario `backup`). `-wal`/`-shm` stay in the snapshot.

### Changed
- **Documentation prepared for the public read-only mirror**: README clone URL
  and badge, CONTRIBUTING (e-mail reporting, no public issue tracker),
  SECURITY supported versions (0.8.x), internal paths removed from comments;
  internal `TODO.md` no longer tracked.

- **Molecule scenarios under `molecule/` now start local Incus VMs by default**
  (Ubuntu 24.04, 2 vCPU / 4 GiB / 20 GiB; `basic` and `light` 4 / 8 GiB). The
  platform and driver part moved out of the ten `molecule.yml` into the shared
  `.config/molecule/config.yml`; `DRAYVE_MOLECULE_DRIVER=molecule_hetznercloud`
  selects the previous Hetzner driver. `make test-*` targets only require
  `HCLOUD_TOKEN` for that value. Role-level scenarios (`common`, `docker`) are
  unchanged. See `docs/testing.md`.

- **Molecule scenarios take the Docker registry mirror from
  `DRAYVE_MOLECULE_REGISTRY_MIRROR`** (empty = no mirror) instead of the
  hard-coded `http://192.0.2.10:5000` (a documentation address) in nine
  `molecule.yml`; set once in `.config/molecule/config.yml`, so `integration`
  gets it too. The release-gate workflows set it to the pull-through cache of
  the runner VM. New `scripts/list-ci-images.py` lists the images to warm it.

- **behaviour change: `authentik_image` default is now
  `ghcr.io/goauthentik/server:2025.10.4`** (was `:2025.2.4`; compose template
  fallback, `vars.yml` and both Authentik Molecule scenarios). `2025.2.4` is
  published for arm64 only, so `molecule/authentik` and `molecule/authentik-ldap`
  could not start the server on an amd64 host; `2025.10.4` is a multi-arch index
  (linux/amd64 + linux/arm64). Existing hosts must NOT jump straight from
  2025.2.x: upstream requires upgrading through every release line
  (2025.4, 2025.6, 2025.8, 2025.10, latest patch each) with a database backup
  before each step. Pin `authentik_image` in the site repo to the next line
  first and walk up, then drop the pin. Since 2025.10 authentik no longer uses
  Redis; the `authentik-redis` container is still rendered but now unused
  (`AUTHENTIK_REDIS__*` is ignored) and authentik opens ~50% more PostgreSQL
  connections.

## [0.8.6] - 2026-10-02

### Changed
- journald: set `MaxFileSec` (new variable `journald_max_file_sec`, default
  `1day`) so the 14-day `MaxRetentionSec` also holds on low-volume hosts;
  journald deletes only whole archived files and would otherwise keep entries
  up to a month in the active file.
- **behaviour change: `backup_kedge_exclude_volumes` default is now
  `"traefik_logs crowdsec_db loki_data"`** (was `"traefik_logs"`). The CrowdSec
  database (alerts/decisions per IP) and Loki data (log lines) no longer end up
  in restic snapshots. Both start empty after a restore; run the deploy with
  `--tags secrets,deploy,crowdsec` afterwards so the Traefik bouncer key is
  registered again. Existing snapshots are not touched.

### Added
- `backup_kedge_exclude_paths` (default empty), rendered as kedge's
  `SYSTEM_PATHS_EXCLUDE`: restic `--exclude` patterns for paths below a bind
  mount (e.g. `/data/grocy/log`).

## [0.8.5] - 2026-10-01

### Changed
- **behaviour change: hosts move kedge to v0.5.1 on the next backup-playbook
  run.** `backup_kedge_version` default `v0.3.4` -> `v0.5.1`; before, a run
  would have reset a hand-updated `/opt/kedge` (e.g. `v0.5.0-17-gb43389e` on
  `prod-genua`) back to `v0.3.4`. `backup_kedge_repo` default is now the
  public GitHub mirror `https://github.com/swaldtmann/kedge.git` instead of
  `https://git.authbox.de/stephan/kedge.git` — the Forge requires a login and
  hosts have no credentials. Existing checkouts are re-pointed automatically
  (`ansible.builtin.git` runs `git remote set-url origin` when `repo` differs
  from the checkout's `origin`); `force: false` is kept, so local
  modifications in `/opt/kedge` still fail the task instead of being
  overwritten. Sites can override `backup_kedge_repo`/`backup_kedge_version`.

### Fixed
- **"Clone kedge repository" can no longer hang.** The task now sets
  `GIT_TERMINAL_PROMPT=0`; an unreadable repo fails immediately with
  `terminal prompts disabled` instead of waiting for a username (an
  `ansible-playbook --check --diff` run hung 11 minutes on it).

## [0.8.4] - 2026-10-01

### Added
- **CrowdSec signal sharing off by default** — new role default
  `crowdsec_signal_sharing: false` (`roles/traefik`). The role renders
  `crowdsec/config.yaml.local` (`api.server.online_client.sharing`), mounted
  read-only into the crowdsec container; the community blocklist is still
  pulled (no `DISABLE_ONLINE_API`). The deploy role force-recreates crowdsec
  when the file changes. Needs CrowdSec >= v1.6.4; CrowdSec's docs note the
  sharing setting can change how many IPs the community blocklist delivers
  (plan-dependent).
- **14-day log retention** — Traefik access log and journald are now
  bounded. `roles/traefik` deploys `/etc/logrotate.d/drayve-traefik`
  (daily, `rotate` = `traefik_access_log_retention_days` - 1 = 13,
  `maxage 14`, USR1 to the `traefik` container); the log path is derived
  from the compose project volume `drayve_traefik_logs` under Docker's
  data-root (`docker_daemon_extra['data-root']`, default `/var/lib/docker`),
  overridable via `traefik_access_log_path`. `roles/common` sets journald
  `MaxRetentionSec` from `journald_max_retention_sec` (default `14day`).
  `roles/backup` gains `backup_kedge_exclude_volumes` (rendered as
  `BACKUP_EXCLUDE_VOLUMES`, default `traefik_logs`) so the access logs no
  longer end up in restic snapshots; the misleading comment on
  `backup_kedge_exclude_mounts` is corrected. Behaviour change on existing
  hosts: journald restarts once (handler) and old journal/access-log data
  beyond 14 days is deleted.
- **Opt-in `X-Clacks-Overhead: GNU Terry Pratchett` response header** — new
  `stack.yaml` key `headers.clacks` (bool, default `false`). When `true`, the
  traefik role writes `traefik/config/dynamic/clacks.yml` (middleware
  `clacks@file`, `customResponseHeaders`) and the static config attaches it
  to the `websecure` entrypoint, so every router gets the header (same
  mechanism as `crowdsec@file`). With the default (`false`) the rendered
  `traefik.yml` stays byte-identical to v0.8.3 and no `clacks.yml` is
  written (a stale one is removed). `scripts/validate-stack.py` rejects a
  non-boolean value. Replaces hand-editing `traefik.yml` after each deploy.

## [0.8.3] - 2026-09-25

### Added
- **Optional HTTP Basic-Auth + host label for the Promtail Loki client**
  — lets Promtail push to an external Loki behind Basic-Auth (e.g. nginx),
  with several hosts writing into the same instance distinguishable by an
  `external_labels.host` value. New `stack.yaml` keys
  `monitoring.loki_basic_auth_user` / `monitoring.loki_host_label` (flat
  equivalents `monitoring_loki_basic_auth_user` / `monitoring_loki_host_label`,
  `roles/monitoring/defaults`), password in `secrets.yml` as
  `monitoring_loki_basic_auth_password` (`roles/secrets`) — never in
  `stack.yaml` or rendered config. The password is written to a dedicated
  file (`monitoring/promtail/loki-basic-auth-password`, mode `0600`) and
  referenced via Promtail's `basic_auth.password_file`
  (`roles/monitoring/templates/promtail-config.yml.j2`); no plaintext
  password ever appears in the rendered config or `docker-compose.yml`.
  Hard requirement, same idiom as `docker_daemon_extra` (v0.8.2): with both
  vars unset (the default), the rendered `promtail-config.yml` and the
  Promtail service block in `docker-compose.yml` stay byte-identical to
  v0.8.2 — Promtail force-recreates on any config change
  (`roles/monitoring/tasks/main.yml`), so drift here would restart Promtail
  on every existing Drayve host on its next deploy. Proven via render
  comparisons against the frozen v0.8.2 templates, unset and set
  (`tests/python/test_promtail_template.py`).

## [0.8.2] - 2026-09-25

### Added
- **`docker_daemon_extra` — host-specific `/etc/docker/daemon.json` overrides**
  — new `docker_registry_mirrors`-sibling var (`roles/docker/defaults`,
  empty dict by default) merged over the base daemon.json (`log-driver`,
  `log-opts`, optional `registry-mirrors`) via `combine`. Lets a consumer
  set host-specific Docker Engine settings (e.g. a non-default
  `data-root`, `runtimes.nvidia`) without forking the template. Hard
  requirement: with `docker_daemon_extra` empty (the default), the
  rendered daemon.json is byte-identical to the pre-existing output —
  the role restarts Docker whenever the file changes
  (`ansible/roles/docker/tasks/main.yml`), so any drift here would
  restart Docker on every existing Drayve host on its next deploy. Proven
  via a render comparison against the frozen v0.8.1 template, both
  without and with `registry-mirrors` set
  (`tests/python/test_docker_daemon_template.py`).

### Fixed
- **cadvisor scraped every cgroup on the host, not just Docker containers**
  (EWH-W-173 Folgebefund, 2026-09-22) — the cadvisor service had no
  `command:`, so its default flags applied and it exposed metrics for every
  cgroup on the host (systemd slices, kernel cgroups), not just Docker
  containers. On prod-cloud (`monitoring.profile: full`) this produced 75
  distinct `id` label values for ~15-18 actual containers and 4.463 active
  Prometheus series (57 % of the host's total), driving Prometheus memory
  from 233 MiB to 642 MiB within 40 h after the EWH-W-173 cadvisor OOM fix
  made cadvisor stable enough to be scraped continuously for the first
  time. Added `--docker_only=true` to the cadvisor command
  (`ansible/templates/docker-compose.yml.j2`) to scope it to Docker
  containers only. Checked all `stack.yaml` consumers before the template
  change: `drayve-prod-genua` has cadvisor explicitly off, `drayve-ticket`
  (`profile: none`), `drayve-greenfield` (`profile: light`) and
  `drayve-rezepte` (`profile: minimal`) never enable cadvisor — only
  `ewh-stack` (prod-cloud, `profile: full`) is affected.

## [0.8.1] - 2026-09-10

### Added
- **Optional Grafana Slack contact point for severity=critical alerts**
  (KIG-W-054 Schritt 2b) — new secret var `grafana_slack_token`
  (`roles/secrets`) and `grafana_alert_slack_channel` (plain var) enable
  `SLACK_TOKEN` on the Grafana container and deploy a `type: slack` contact
  point (`contact-points-slack-critical.yaml`, bot `reggi_woos_ki`), gated
  on `grafana_slack_token` — same off-by-default idiom as the webhook/SMTP
  contact points. Fails fast if the token is set but
  `grafana_alert_slack_channel` is empty. The AFKI-W-239 cross-tag
  delete-guard is extended to protect the new file.

### Fixed
- **`policies.yaml` root routing never followed a host off the retired
  `kigulls-api-webhook` path** — the only task that ever deployed
  `policies.yaml` was gated on the legacy `grafana_alert_api_token`. A host
  that migrated to SMTP-only (KIG-W-054, v0.8.0, token unset) got no
  `policies.yaml` at all and silently fell back to Grafana's built-in
  default receiver instead of `grafana-smtp-email`. A new, independent
  policy-deploy task now fires whenever `grafana_smtp_host` OR
  `grafana_slack_token` is set: root receiver is `grafana-smtp-email` when
  SMTP is configured, otherwise Grafana's own built-in default
  (`grafana-default-email` — never an undefined receiver); a
  severity=critical route to `slack-critical` with `continue: true` is
  added when Slack is configured. The webhook-path removal task is refined
  so it only deletes `policies.yaml` when webhook, SMTP and Slack are all
  unset, and the AFKI-W-239 guard is extended to match. Additive: the
  webhook contact point/policy and the SMTP/Slack contact points themselves
  are untouched.

## [0.8.0] - 2026-09-09

### Added
- **Optional Grafana alert email contact point via SMTP** (KIG-W-054) — new
  secret vars `grafana_smtp_host`/`grafana_smtp_port`/`grafana_smtp_user`/
  `grafana_smtp_password`/`grafana_smtp_from_address` (`roles/secrets`) and
  `grafana_alert_email_to` (plain var) enable `GF_SMTP_*` on the Grafana
  container and deploy a `type: email` contact point
  (`contact-points-email.yaml`), gated on `grafana_smtp_host` — same
  off-by-default idiom as the existing `kigulls-api-webhook` contact point
  (`grafana_alert_api_token`). Additive: the webhook contact point and
  `policies.yaml` routing are untouched, no host sees a behavior change
  without setting `grafana_smtp_host`. Fails fast (`ansible.builtin.assert`)
  if SMTP is enabled but `grafana_alert_email_to` is empty. The AFKI-W-239
  cross-tag delete-guard (oops-0096) is extended to also protect
  `contact-points-email.yaml` from being deleted by a `--tags monitoring`
  run that skipped `secrets`. Part of the KIgulls-Schwarm-Rueckbau — the
  webhook path itself is retired in a separate step.

## [0.7.5] - 2026-07-31

### Fixed
- **`playbooks/deploy.yml` never ran the `common` role** (EWH-W-139
  Nachtrag) — `common` (journald, SSH hardening, UFW, swap, drayve
  user/dirs) only ran during `make provision` (first deploy). Any
  template fix landing in `common` afterwards — including the 0.7.4
  `journald_forward_to_syslog` fix — silently never reached an
  already-provisioned host again on ordinary `make deploy-prod` runs.
  Live-verified on `prod-genua`: after a clean 0.7.4 deploy,
  `/etc/systemd/journald.conf` still had `ForwardToSyslog` commented out.
  `common` is now the first role in `deploy.yml`'s `Deploy` play — all its
  tasks are idempotent (apt present-state, guarded swap creation, UFW
  allow-rules, lineinfile), so re-applying on every deploy is a no-op once
  a host is in the desired state, and corrects real config drift when it
  isn't.

## [0.7.4] - 2026-07-31

### Fixed
- **journald no longer duplicates container logs into `/var/log/syslog`**
  (EWH-W-139) — the `docker` role fixes `log-driver=journald`, but nothing
  ever disabled journald's own `ForwardToSyslog` (systemd default is
  enabled when unset). Every container log line existed twice on disk: once
  in journald (with its own documented retention), once in an undocumented
  `/var/log/syslog` copy. New `journald_forward_to_syslog` var (default
  `false`) in the `common` role sets `ForwardToSyslog=no`. Verified on
  `prod-cloud`/`prod-genua` no consumer (CrowdSec, Promtail) reads
  container lines from `/var/log/syslog` — safe to disable.

## [0.7.3] - 2026-07-31

### Fixed
- **`backup_kedge_post_hook` wiring** (KEDGE-W-012) — the kedge backup role
  templated `BACKUP_PRE_HOOK` only; `BACKUP_POST_HOOK` (kedge's native
  post-backup hook, see `backup.sh`) had no matching Ansible var or template
  line. The 0.7.1 freshness dashboard and its `kedge_backup_last_success`
  metric assumed hosts would wire `tools/backup-freshness-write` via this
  hook — nothing actually could, since the slot didn't exist. Adds
  `backup_kedge_post_hook` (default `""`, same idiom as the pre-hook var).

## [0.7.2] - 2026-07-29

### Added
- **Optional per-host Grafana alert-rules override** (DRAYVE-W-014) —
  `deploy/<host>/grafana-alert-rules.yaml` under `ops_secrets_root`, copied
  if present, removed if not (same idiom as `compose.override.yml`). Closes
  the gap that made prod-cloud's alert rules a hand-maintained,
  never-versioned host artifact outside the deploy pipeline.

## [0.7.1] - 2026-07-29

### Changed
- **Backup freshness dashboard generalized** (partial pick from
  `ewh-cloud-dashboard-fix-v0.6.4`, DRAYVE-W-014): panels rewired from
  brittle Loki log-string matching to a Prometheus freshness metric
  (`kedge_backup_last_success`), generalized from the host-specific
  `cloud_` prefix so any host wiring kedge's new
  `tools/backup-freshness-write` via `BACKUP_POST_HOOK` gets working
  panels out of the box.

## [0.7.0] - 2026-07-29

### Fixed
- **Prometheus config changes never reached the running container**
  (DRAYVE-W-012) — the config is a single-file bind mount; an atomic
  write+rename (new inode) left the running container bound to the old
  one, and the prior `/-/reload` API call re-read the (from its view
  unchanged) old file. Scrape-job/alert changes silently never applied
  until someone manually force-recreated the container. Now
  force-recreates Prometheus on config change, same pattern as
  Traefik/Authelia/CrowdSec.

## [0.6.9] - 2026-07-29

First mainline release after retiring the per-host tag lines
(`genua-grafana-alert-*`, `ewh-cloud-*`) — consumers should pin release tags
from here on (DRAYVE-W-013).

### Added
- **Optional Grafana alert-webhook contact point** (`kigulls-api-webhook`) —
  wires the `grafana_alert_api_token` secret end to end so Grafana alerting
  can reach an external alert endpoint. Off by default: empty secret means
  no alerting files, no compose change. Previously hand-copied onto genua,
  cloud, hub and kakapo; now versioned.
- **Optional node_exporter textfile collector** —
  `monitoring_node_exporter_textfile: true` mounts a host-side textfile
  directory read-only into node_exporter for custom metrics (EWH-W-128).
  Off by default, no behavior change for existing consumers.
- **`host-update.yml` hardening** (AFKI-W-158) — docker packages held during
  apt-upgrade, external domain smokes with retry instead of blind sleep,
  on-failure recovery only on genuine failed exits.
- **`require-ticket-ref` commit-msg hook** (`.githooks/`, CW-W-198).

### Fixed
- **Tag-scoped deploys could silently skip the secrets role and destroy
  state** — four cross-tag guards (AFKI-W-233/238/239/240): `.env`
  templating now fails hard when secrets facts were never loaded;
  cadvisor/node Prometheus scrape jobs are gated on their `_mon_*` service
  flags; Grafana alert deletion and CrowdSec bouncer registration are gated
  on a secrets sentinel; Authelia DB deletion is guarded against the
  unloaded-secrets false-`changed` that would wipe 2FA registrations,
  sessions and tokens.
- **stack-overview dashboard query robustness** (partial pick from
  `ewh-cloud-dashboard-fix-v0.6.4`, DRAYVE-W-013): container-down stat via
  time-since-last-seen instead of flaky offset diff, memory panel
  `sum by (name)`, log-error regex with word boundary to cut false
  positives. (The backup dashboard rewire stays out until its host-specific
  metric is generalized — DRAYVE-W-014.)

## [0.6.8] - 2026-07-18

### Fixed
- **`acme_dns_provider` was silently ignored** — `stack.yaml`'s
  `acme_dns_provider`/`acme_dns_env_vars`/`acme_dns_propagation_delay` had no
  resolve task mapping them to Ansible vars, and even where they did apply,
  every Traefik router label hardcoded `certresolver=letsencrypt` (the
  HTTP-01 resolver) — the correctly-configured `letsencrypt-dns` resolver in
  `traefik.yml.j2` was defined but never referenced. New `acme_challenge`
  setting (`http`, default, or `dns`) now actually switches the resolver
  used by every router. DRAYVE-W-011.
- Verified (no code change needed): the pinned `traefik:v3.6` image bundles
  lego v4.35.x, well past the v4.27 release that added Hetzner Cloud DNS API
  support (`HETZNER_API_TOKEN`, already Drayve's default) — the legacy
  `dns.hetzner.com` API concern from DRAYVE-W-011 Fund 2 was already resolved
  upstream by the time it was investigated.

## [0.6.6] - 2026-07-16

### Fixed
- **`deploy : Docker compose up` idempotence-flake** — `changed_when` matched
  bare `'Started'` in `docker compose up` output, which Compose also prints
  when a container is merely restarted without any config change (e.g. a
  `depends_on: condition: service_healthy` dependency getting re-evaluated
  on every `up` and hitting a health-poll race). This caused sporadic
  Molecule idempotence failures on the auth-provider scenarios (authelia,
  authentik, authentik-ldap, integration — the heaviest/slowest-converging
  ones, giving the race the widest window). Now only `'Created'`/`'Recreated'`
  count as changed — real drift, not a benign restart. CW-W-181.

## [0.6.1]

### Fixed
- **`.kedge.env.j2` quoting bug** — `BACKUP_EXCLUDE_MOUNTS` rendered without
  shell quotes, so a space-separated multi-path value broke `source
  .kedge.env` itself (bash tried to run the second path as a command),
  aborting `kedge backup` under `set -e` before it ran. Blocked
  `monitoring: profile: full` stacks, where kedge's `discover_bind_mounts`
  picks up cAdvisor's `/` rootfs mount plus node-exporter/promtail system
  paths (`/sys`, `/var/log`, `/var/run`, `/var/lib/docker`) and needs all
  of them excluded at once. Found live on EWH-W-132's persistent cutover
  lab (P5.6c). Added a regression test that actually `source`s the
  rendered env file in bash instead of just parsing `KEY=value` lines —
  the prior test suite would not have caught this.

## [0.6.5] - 2026-07-15

### Changed
- **`backup_kedge_version` default bumped v0.3.2 -> v0.3.4** — v0.3.3 fixes
  `KEDGE_VERSION` falling back to `dev` when kedge runs through drayve's
  `/usr/local/bin/kedge -> /opt/kedge/backup.sh` symlink (unresolved
  `SCRIPT_DIR` broke `git describe`); v0.3.4 is a shellcheck-only cleanup
  on top. Also corrected `docs/backup-with-kedge.md`'s tunables table,
  which still listed the stale `v0.3.1` default.

## [0.6.4] - 2026-07-15

### Added
- **kedge cron fail-signal wrapper** — new `backup_kedge_cron_wrapper` var
  wraps both the `kedge backup` and `kedge prune` cron lines with a
  generic `<wrapper> <job-name> -- <cmd...>` contract (e.g. a fail-signal
  helper). kedge's own `BACKUP_FAIL_HOOK`/`BACKUP_POST_HOOK` only fire from
  `cmd_backup`'s cleanup trap — `cmd_prune` has no hook or healthcheck
  integration at all, so a per-job cron wrapper is the only place that
  covers both uniformly. Empty (default): cron lines are unwrapped, byte-
  identical to before this option existed. Anlass: CW-W-178 RCA — prod-genua
  had fail-alerting (AFKI-W-219, `alert-pub`) hand-patched directly into
  `/etc/cron.d/kedge-genua`/`kedge-genua-prune`, invisible to and
  incompatible with the templated `/etc/cron.d/kedge-<stack_name>` file.

## [0.6.3] - 2026-07-15

### Fixed
- **Grafana never got the `auth@file` middleware** — `landing` and `dashboard`
  (Traefik's own UI) were gated behind `auth@file` whenever `auth_provider !=
  'none'`, but `grafana`'s router labels never got the same treatment. Grafana
  relied solely on its own native login (admin/`GF_SECURITY_ADMIN_PASSWORD`,
  or OIDC auto-login for authelia/authentik), so with `auth: provider: basic`
  it was the only public admin surface without an infra-level BasicAuth gate.
  Found live on ewh-lab (EWH-W-132/EWH-W-131 Folge, 2026-07-15) rolling out
  `auth:basic`. Now consistent with landing/dashboard for every
  `auth_provider != none`.

## [0.6.2]

### Added
- **kedge `BACKUP_PRE_HOOK` passthrough** — new `backup_kedge_pre_hook` var
  renders `BACKUP_PRE_HOOK` in `.kedge.env.j2` (quoted, same fix class as
  `BACKUP_EXCLUDE_MOUNTS` above). Lets a stack run an arbitrary command
  before kedge's own backup steps — e.g. dumping a native (non-Docker)
  service into a fixed path that a bind-mount entry then hands to kedge's
  external-mount archiver. Anlass: EWH-W-132, ewh-lab runs a native `ds389`
  directory server outside any container; kedge's Compose-only
  auto-discovery can't see it otherwise.
- **Declarative OIDC clients** (W-144) — `stack.yaml` accepts
  `auth.oidc_clients` (list), `auth.authorization_policies` and
  `auth.claims_policies` (dicts). The Authelia config template iterates
  over the list instead of the previous Grafana-only hardcode. Per-client
  plain secret comes from `host_secrets.authelia_oidc_<id>_secret`, the
  PBKDF2-SHA512 hash is generated once on the host
  (`<authelia-data>/.oidc_<id>_hash`), and the plain secret is exposed to
  downstream services as `AUTHELIA_OIDC_<ID>_SECRET` in `.env`.
  Backward-compatible: stacks without `auth.oidc_clients` keep the legacy
  single Grafana client. Anlass: S328-Folge12 — Forgejo SSO outage caused
  by `make deploy-prod` re-templating manual OIDC additions. See
  `docs/auth-oidc-clients.md`.
- **`make deploy-check-fast`** (W-131) — fast static validation of
  `stack.yaml` and host secrets without touching the target host.
  Runs `playbooks/validate.yml` locally and asserts: preflight vars,
  `apps[].category`, `host_secrets.lldap_jwt_secret`/`lldap_key_seed`
  when `auth.lldap` is enabled, and kedge backup prerequisites when
  `backup.target=kedge`. Replaces the routine "did I break the
  config?" use of `deploy-check` while the deep dry-run remains
  structurally broken in v0.4.x.
- **lldap ENV-coverage** — drayve compose env now drives the lldap
  config knobs that previously fell through to the docker-image default
  (`LLDAP_LDAP_USER_EMAIL`, `LLDAP_HTTP_URL`, `LLDAP_VERBOSE`). Combined
  with the existing JWT/key-seed/key-file settings, the env-block is now
  the single source of truth for everything drayve manages.
- `LLDAP_HTTP_URL=https://ldap.<drayve_domain>` makes password-reset
  email links work — the docker default `http://localhost` is unusable
  in production.
- `lldap_verbose` (default `false`) toggles `LLDAP_VERBOSE` for
  on-demand debug logging without an image switch.
- Consumers can extend / override any other `LLDAP_*` knob via
  `deploy/<host>/env.override` per upstream contract
  (lldap_config.docker_template.toml: *"All values can be overridden
  through environment variables"*).

### Changed
- **Kedge cron now lives in `/etc/cron.d/kedge-<stack_name>`** instead of
  the root crontab (Ansible `cron` module). Single file holds both the
  daily backup and the weekly prune entry. Rationale: visible to
  `ls /etc/cron.d/`, debuggable without `crontab -l`, follows distro
  convention (apt packages drop their cron jobs there), atomically
  versionable via template checksum, and matches the legacy AFKI-W-044
  layout that consumers already know.
- New canonical `stack_name` fact resolved from `stack.name` (stack.yaml)
  with fallback to `drayve_name` then `inventory_hostname`. Drives the
  cron file name today; available to other roles for derived artefact
  names.
- `backup_kedge_version` default bumped from `v0.3.1` to `v0.3.2`
  (kedge tool/format-version split, see kedge#21).

### Migration
- Existing installs with `target=kedge`: the next deploy will (a) remove
  any stale `drayve-backup`, `drayve-kedge-backup`, `drayve-kedge-prune`
  entries from the root crontab, (b) write
  `/etc/cron.d/kedge-<stack_name>`. Old hand-managed files like
  `/etc/cron.d/kedge-genua` (different name from `stack.name`) are NOT
  touched — remove them by hand once the new file is verified, or rename
  before the deploy so the template idempotently replaces them.

### Added
- **Per-install lldap private key** — `roles/lldap/` now requires
  `lldap_key_seed` (>= 12 chars, 32 generated by
  `scripts/secrets-generate.sh`). Compose-template forwards
  `LLDAP_KEY_SEED` and pins `LLDAP_KEY_FILE=` (empty) so lldap derives
  the private key deterministically from the seed only.
- Without the seed, lldap >= v0.6 falls back to the docker-template
  default `key_seed = "RanD0m STR1ng"` (lldap/lldap@main
  `lldap_config.docker_template.toml` L118), shared across every drayve
  install — pw-hash isolation across installs was effectively broken.
- The empty `LLDAP_KEY_FILE` also sidesteps the lldap >= v0.6
  ambiguous-source bail (lldap/lldap#778) where a present
  `key_seed` plus an existing `server_key` file aborts on container
  restart. Existing installs migrate without pw-hash loss as long as
  `host_secrets.lldap_key_seed` matches the pre-existing
  `lldap_config.toml` `key_seed` value.

## [0.5.0] - 2026-05-07

### Added
- **`backup.target: kedge`** — backup role can now delegate to the
  [kedge](https://codeberg.org/StephanWaldtmann/kedge) CLI instead of
  running its in-role restic wrapper. When selected, the role:
  - installs `restic`, `jq`, `rsync`, `git`,
  - clones `kedge` to `backup_kedge_install_dir` (default `/opt/kedge`)
    pinned to `backup_kedge_version` (default `v0.3.1`),
  - symlinks the CLI to `/usr/local/bin/kedge`,
  - renders `/root/.kedge.env` from `host_secrets`
    (`templates/.kedge.env.j2`, mode 0600, `no_log: true`),
  - installs two idempotent cron entries: daily `kedge backup`
    (`backup_schedule`) and weekly `kedge prune`
    (`backup_prune_schedule`, default `30 4 * * 0`),
  - removes the legacy `drayve-backup` cron entry to avoid double-runs.
- New role defaults: `backup_kedge_repo`, `backup_kedge_version`,
  `backup_kedge_install_dir`, `backup_kedge_env_file`,
  `backup_kedge_log_file`, `backup_kedge_stack_dir`,
  `backup_kedge_restic_repository`, `backup_kedge_stop_stack`,
  `backup_kedge_exclude_mounts`, `backup_kedge_healthcheck_url`,
  `backup_prune_schedule`.
- New required `host_secrets` keys when `backup.target: kedge`:
  `backup_restic_password` (already used by legacy targets) and
  `backup_kedge_restic_repository` (or set as a stack var).
- `docs/backup-with-kedge.md` — usage and migration notes.

### Changed
- Backup role splits cron deployment per target. The legacy
  `local`/`sftp` cron job (`drayve-backup`) is unchanged; the kedge
  target installs `drayve-kedge-backup` + `drayve-kedge-prune` instead.
- Restic install task gated to `local`/`sftp`; the kedge dependency
  task installs the same plus `jq`, `rsync`, `git`.

### Deprecated
- `backup.target: local` and `backup.target: sftp` — the in-role restic
  wrapper. No removal in 0.5.x; `kedge` is the recommended target for
  new deployments. Migration: see `docs/backup-with-kedge.md`.

## [0.4.1] - 2026-05-06

### Fixed
- **secrets role: sops decrypt now runs in `--check` mode**
  (`ansible/roles/secrets/tasks/main.yml`). The decrypt command task was
  silently skipped under `ansible-playbook --check`, leaving
  `host_secrets` unset; the plaintext-fallback `include_vars` then loaded
  the still-encrypted YAML and produced a `host_secrets` dict without any
  of the real secret keys. With v0.4.0's new `lldap_jwt_secret`
  length-assertion this surfaced as a `deploy-check` failure on every
  sops-mode host. Fix: `check_mode: false` on the read-only decrypt
  command. dry-run results are now meaningful again.

## [0.4.0] - 2026-05-06

### Added
- `make test-syntax-provision` — Ansible syntax-check for `provision.yml`
  with required stub vars (`drayve_name`, `domain`, `provider_type=manual`).
  Closes the test gap noted in v0.3.1 hotfix discussion.
- **Preflight variable validation** (`ansible/tasks/preflight_vars.yml`) —
  imported as the first task of `deploy.yml` and `backup.yml`. Asserts
  that `drayve_domain`, `drayve_root`, `ops_secrets_root`, and
  `drayve_user` are defined and non-empty before any role runs. On
  failure, prints current values plus a hint about inventory layout and
  `docs/quickstart.md`. Replaces the late, cryptic variable-resolution
  errors that surfaced when `group_vars/all/vars.yml` was not loaded
  (W-115).
- **Bouncer-watchdog gating regression test** —
  `tests/python/test_bouncer_watchdog_gating.py` pins the gating
  conditions so regressions in the systemd-timer scaffolding are caught
  at unit-test speed (W-119).
- **`ansible/consumer.mk`** — shared Makefile snippet for downstream
  consumer repos (drayve-prod-genua, drayve-rezepte). Provides
  `vendor`, `deploy`, `deploy-prod`, `provision`, `validate`, `status`,
  `logs`, `backup`, `burn` targets plus required-var asserts as a
  single `include`. Replaces ~35–36 lines of drift-prone boilerplate
  per consumer; both consumers switched in lockstep with this release
  (W-126).

### Fixed
- `make test-syntax` no longer swallows ansible-playbook errors. The
  previous pipe ended with `... | grep -vE '...' || true`, which made the
  whole pipeline exit 0 even when `--syntax-check` failed. Replaced with
  `set -o pipefail && ... | (grep -vE '...' || true)`.

## [0.3.0] - 2026-05-02 — single-app hardenings + DNS provider choice

A consolidated harvest of frictions surfaced while bringing up Mealie on
its own host (rezepte.ewaldshof.de). Most patches keep existing
multi-app stacks (drayve-prod-genua, drayve-ewh-dev) working unchanged
behind backward-compatible defaults; one is breaking for downstreams
that overrode `ops_repo_root` directly (see migration below).

### Added
- **Configurable ACME DNS-01 provider** — `stack.acme_dns_provider`,
  `stack.acme_dns_propagation_delay`, `stack.acme_dns_env_vars` replace
  the hardcoded `hetzner` / `30s` / single-token configuration. Hosts
  whose DNS lives at Cloudflare, Netcup, Route 53, etc. no longer need
  to fork the Traefik template (W-107).
- **Automatic Traefik routing label for multi-network services** —
  drayve scans `compose.override.yml` during deploy and injects
  `traefik.docker.network=drayve_default` on services that join two or
  more networks and route through Traefik. Prevents the "504 with
  healthy container" trap that took rezepte.ewaldshof.de down for
  about 5.5h. Configurable via `multinet_primary_network`; user-pinned
  labels are preserved (W-112).
- **`make first-deploy NAME=`** — actionable error when deploy is run
  on an unprovisioned host (W-109 #3).
- **`apps[].category` is now required** — schema validation fails with
  a precise error instead of letting the landing template crash
  (W-109 #5).
- **Single-app host opt-out for the apex landing page** —
  `stack.single_app: true` (or `services.landing.enabled: false`)
  removes the landing container without override hacks (W-109 #6).
- **CrowdSec bouncer self-heal watchdog** — systemd-timer-driven
  health probe restarts Traefik when the bouncer plugin enters
  fail-closed or hold-mode after LAPI restarts. Ships with 20 bats
  tests; opt-out via `bouncer_watchdog_enabled: false` (W-109 #7).
- **`make test-unit`** — pytest + bats runners for unit-level checks
  that don't need a live host.
- **`docs/dns-providers.md`** — provider matrix and switching guide.
- **`docs/single-app-host.md`** — single-app deploy walkthrough
  (W-109 #9).

### Changed
- **`ops_repo_root` split into `ops_secrets_root` + `ops_deploy_root`**
  — secrets-role and deploy-role no longer fight over the same
  variable. Single-app sites can keep an OSS-conformant `deploy/<host>/`
  layout without symlink trickery (W-109 #1, see migration below).
- **`env.override` supports SOPS transparently** — drayve detects
  encrypted env.override files (`sops:` header / `ENC[` heuristic) and
  decrypts via `community.sops`. Plain-text env.override still works
  unchanged. Closes the "sops creation_rule plus plaintext lookup"
  reflex-trap that bricked drayve-rezepte (W-109 #2 / W-112 part 2).

### Documentation
- README requirements section now states explicitly that drayve assumes
  Ubuntu LTS hosts. Distro-agnostic docker-role is tracked but
  deferred (W-109 #4).
- `docs/secrets.md` documents the env.override SOPS mode and the
  per-app secrets migration path (W-109 #8).

### Migration

For consumers of pre-0.3.0:

1. Replace any `ops_repo_root: ...` overrides with the appropriate of
   `ops_secrets_root` (where your secrets / `deploy/<host>/` live) and
   `ops_deploy_root` (where the drayve framework lives — usually a
   submodule path or vendored copy). The shipped `make` targets infer
   the right values; manual playbook invocations need both vars set.
2. Stacks with `apps:` must set `category` on every entry. Run
   `make validate NAME=<host>` to find missing values.
3. `compose.override.yml` files for multi-network services no longer
   need a manual `traefik.docker.network=...` label — drayve injects
   it. Existing labels are preserved, so no action required, but the
   workaround can be removed for clarity.

## [0.2.0] - 2026-04-27 — initial public release

History before this tag was squashed during the OSS push. The items below
describe the feature set shipped in v0.2.0; issue/commit references point
to pre-squash history and are no longer reachable in this repository.


### Security
- OIDC client_secret hashed — Authelia config now uses PBKDF2-SHA512 hashes instead of plaintext (#59)
- CrowdSec IP whitelist — `security.crowdsec_whitelist` in stack.yaml, deployed as parser-level whitelist (#S167)

### Fixed
- LLDAP groupId dynamic — resolved via GraphQL instead of hardcoded `3` (#58)
- LLDAP email collision — check if user exists before `createUser` mutation (#69)
- LLDAP healthcheck timing — increased `start_period` to 20s, reduced interval to 5s (#85)
- Grafana Feature-Toggle — `GF_FEATURE_TOGGLES_DISABLE=kubernetesDashboards` prevents 403 on OIDC users (#82)
- Grafana dashboard queries — precise error/warning regex, CrowdSec NaN guard, correct metric names
- Grafana restart guard — skip `docker compose up` when compose file doesn't exist yet
- htpasswd idempotent — basic auth file only generated once, not on every deploy
- validate-stack warnings — suppress `acme_email` warning for example files (#89)

### Added
- `make dashboards NAME=` — deploy only Grafana dashboards/datasources without full redeploy (#87)
- `make bans/unban NAME=` — manage CrowdSec decisions from CLI (#S167)
- Grafana auto-restart on dashboard/datasource changes
- LLDAP user provisioning — users + groups from stack.yaml, auto-generated passwords
- Grafana OIDC — full SSO via Authelia, role mapping from LLDAP groups
- Landing page apps — user apps from stack.yaml shown on landing page

### Testing
- 3 Molecule scenarios — `authelia`, `basic`, `light`. All pass converge, idempotency, and verification
- 44 Testinfra assertions across all scenarios
- Upgrade-path tested on live instance

### Documentation
- First login guide, files overview, env.override docs

## [0.1.0] - 2026-03-29

### Added
- Multi-host deploy/ structure — framework separated from user infrastructure
- `make init` scaffolds new hosts, `make list` shows configured hosts
- compose.override.yml for user services (Nextcloud example included)
- Ansible roles: common, docker, traefik, auth, authelia, lldap, monitoring, secrets, deploy, backup
- 7 Grafana dashboards (auto-provisioned): Stack Overview, Host, Containers, Traefik, Logs, CrowdSec, Backup
- Landing page with live status badges
- CrowdSec with Traefik bouncer plugin
- stack.yaml single-file config with schema validation
- Quickstart + SOPS secret modes
- Hetzner Cloud + Manual providers
- `make provision/deploy/burn/status/validate/lint`
- Documentation: quickstart, configuration, architecture, secrets
