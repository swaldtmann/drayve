# Architecture

## Overview

Drayve manages a single Docker Compose stack on a single server. All services share one Traefik reverse proxy and one Docker network. You can manage any number of servers, each with its own config.

```
                       +-----------+
                       |  Traefik  |---[ CrowdSec ]
                       +-----+-----+
                             |
              +--------------+--------------+
              |     Docker Network (proxy)  |
              |                             |
  +---------+ +--------+ +-----------+      |
  | Grafana | |  Loki  | | Prometheus|      |
  +---------+ +--------+ +-----------+      |
                                            |
  +----------+ +----------+ +----------+    |
  | Alloy | | cAdvisor | | node_exp |    |
  +----------+ +----------+ +----------+    |
                                            |
  +----------+ +-------+                    |
  | Authelia | | LLDAP |  (if enabled)      |
  +----------+ +-------+                    |
              +-----------------------------+

  +---------------+
  | Landing Page  |
  +---------------+
```

## Framework vs. deployment

Drayve separates the **framework** (tracked in git) from **your infrastructure** (gitignored, lives in `deploy/`).

```
drayve/                          <-- git clone
|
|-- ansible/                     <-- FRAMEWORK (tracked)
|   |-- playbooks/
|   |   |-- provision.yml
|   |   |-- deploy.yml
|   |   +-- burn.yml
|   |-- roles/
|   |   |-- common/             Packages, firewall, SSH, swap, users
|   |   |-- docker/             Docker CE install
|   |   |-- secrets/            Secret distribution
|   |   |-- traefik/            Reverse proxy + TLS + CrowdSec
|   |   |-- auth/               Auth dispatcher (basic/authelia/none)
|   |   |-- authelia/           Authelia SSO
|   |   |-- lldap/              LLDAP user backend
|   |   |-- monitoring/         Grafana, Prometheus, Loki, etc.
|   |   |-- deploy/             Docker Compose up
|   |   +-- backup/             Backup config
|   +-- inventory/
|       +-- group_vars/          Shared defaults (all hosts)
|
|-- deploy/                      <-- YOUR HOSTS (gitignored)
|   |-- hosts.yaml               All hosts, connection info
|   |-- _example/                Template (tracked)
|   |-- webshop/
|   |   |-- stack.yaml           Config for this host
|   |   +-- secrets.yml          Secrets for this host
|   +-- monitoring/
|       |-- stack.yaml
|       +-- secrets.yml
|
|-- config/
|   +-- stack.schema.yaml        Schema definition
|-- scripts/
|   |-- init-host.sh             Scaffold new host
|   |-- secrets-generate.sh
|   |-- secrets-init.sh
|   |-- secrets-template.sh
|   +-- validate-stack.py
|-- examples/
|   |-- stack-minimal.yaml
|   +-- stack-full.yaml
|-- docs/
|-- Makefile
+-- README.md
```

## Frame vs. services

Drayve manages the **frame** — infrastructure that every server needs. Services are independent and connect via Docker labels.

| | Frame (Ansible) | Services (admin-managed) |
|---|---|---|
| **Managed by** | `make provision` / `make deploy` | Admin creates `compose.yml` + `.env` |
| **Lives in** | `/opt/drayve/frame/` on server | `/opt/drayve/services/<name>/` on server |
| **Idempotent** | Yes (Ansible) | N/A (admin responsibility) |
| **Interface** | `stack.yaml` | Docker labels on `drayve` network |

### Docker labels as contract

Services declare their integration with the frame via labels:

| Label namespace | What happens |
|---|---|
| `traefik.*` | Routing, TLS, middleware — standard Traefik |
| `drayve.landing.*` | Landing page: name, icon, category. No label → not on the page |
| `drayve.monitoring.*` | Custom Grafana dashboard from `dashboards/<name>.json`. No label → generic container dashboard only |

All scanning happens at **deploy time** (from compose files), not at runtime (from containers). A service that is restarting does not disappear from the landing page.

## Directory layout on the server

```
/opt/drayve/
|-- frame/                      Ansible-managed infrastructure
|   |-- docker-compose.yml
|   |-- .env
|   |-- traefik/
|   |   |-- config/
|   |   |   |-- traefik.yml
|   |   |   +-- dynamic/
|   |   +-- certs/
|   |       +-- acme.json
|   |-- grafana/
|   |   +-- dashboards/
|   |-- prometheus/
|   |-- loki/
|   |-- alloy/
|   |-- crowdsec/
|   |-- authelia/               (if auth.provider: authelia; authelia_remote runs none —
|   |                            its Traefik forwards auth@file to another host's Authelia)
|   |-- lldap/                  (if auth.lldap: true)
|   +-- landing/
|-- services/                   Admin-managed services
|   |-- nextcloud/
|   |   |-- compose.yml
|   |   +-- .env
|   +-- xwiki/
|       |-- compose.yml
|       +-- .env
|-- dashboards/                 Custom Grafana dashboards (drop-in)
|   +-- nextcloud.json
|-- config/
+-- backups/                    (if backup.target: local)
```

## Provisioning flow

```
make init NAME=webshop DOMAIN=shop.example.com HOST=203.0.113.10
make provision NAME=webshop      # asks for confirmation; CONFIRM=y skips the prompt
       |
       v
+- Phase 1: Create server (hetzner only) -+
|  hcloud server create                    |
|  Wait for SSH                            |
|  Accept host key                         |
|  Add to in-memory inventory              |
+------------------------------------------+
       |
       v
+- Phase 2: Provision host ---------------+
|  secrets    -> distribute secrets        |
|  common     -> packages, firewall, SSH,  |
|                swap, users, directories  |
|  docker     -> install Docker CE         |
|  traefik    -> reverse proxy + TLS +     |
|                CrowdSec bouncer          |
|  auth       -> basic auth or Authelia    |
|  monitoring -> Grafana, Prometheus, Loki |
|  deploy     -> docker compose up         |
+------------------------------------------+
```

For `provider.type: manual`, Phase 1 is skipped entirely.

## Multi-host management

Each host is independent — its own `stack.yaml`, its own `secrets.yml`, its own config. The shared framework (`ansible/roles/`) is the same for all hosts.

```bash
make init NAME=webshop    DOMAIN=shop.example.com    HOST=203.0.113.10
make init NAME=monitoring DOMAIN=mon.example.com     HOST=203.0.113.20
make init NAME=client-xyz DOMAIN=ops.client-xyz.com  HOST=198.51.100.5

# each provision asks for confirmation; add CONFIRM=y to skip the prompt
make provision NAME=webshop
make provision NAME=monitoring
make provision NAME=client-xyz

make list                         # show all hosts
make deploy NAME=webshop          # re-deploy one host
make status NAME=monitoring       # check status
make burn NAME=client-xyz         # asks for confirmation
```

## Logging

The stack uses two log collection strategies by design:

- **Grafana Alloy** uses Docker service discovery to collect all container logs automatically. No per-service config needed.
- **CrowdSec** reads Traefik access logs from a shared volume (`traefik_logs`). It needs structured file-based logs for its parser engine — Docker-SD is not an option here.

Both strategies coexist. When adding new services, container logs are picked up by Alloy automatically. CrowdSec only watches Traefik.

### Log retention (14 days)

- **Traefik access log** — rotated daily by host logrotate (`/etc/logrotate.d/drayve-traefik`, `roles/traefik`): `rotate 13` + `maxage 14`, controlled by `traefik_access_log_retention_days` (default `14`). The `traefik_logs`, `crowdsec_db` and `loki_data` volumes are excluded from the kedge backup (`backup_kedge_exclude_volumes`); paths below a bind mount via `backup_kedge_exclude_paths`.
- **journald** (incl. all container logs, since Docker uses `log-driver: journald`) — `MaxRetentionSec` via `journald_max_retention_sec` (default `14day`, `roles/common`). `MaxRetentionSec` only deletes whole archived journal files, so `MaxFileSec` (`journald_max_file_sec`, default `1day`) forces daily rotation of the active file; otherwise a low-volume host keeps entries beyond 14 days in one long-lived file (systemd default rotation: one month).
- **CrowdSec signal sharing** — off by default (`crowdsec_signal_sharing: false`, rendered as `crowdsec/config.yaml.local`, `api.server.online_client.sharing`). The community blocklist is still pulled; per CrowdSec's docs the sharing setting can affect how many IPs it delivers, depending on plan.

## Monitoring profiles

| Profile | Containers | RAM | Use case |
|---------|-----------|-----|----------|
| `full` | Grafana, Prometheus, Loki, Alloy, cAdvisor, node_exporter | ~800MB | Self-contained monitoring |
| `light` | node_exporter, Alloy | ~50MB | Push metrics to remote Grafana |
| `none` | -- | 0 | No monitoring |

## Authentication

| Provider | Components | Description |
|----------|-----------|-------------|
| `none` | -- | No authentication, all services publicly accessible |
| `basic` | Traefik middleware | HTTP basic auth via Traefik, credentials in secrets |
| `authelia` | Authelia + optional LLDAP | Full SSO portal with session management, 2FA support |
| `authentik` | Authentik (planned) | Enterprise SSO with AD/SAML/OIDC |
| `authentik_remote` | Traefik forwardAuth only | No auth container on the site; `auth@file` asks a central Authentik on another host (proxy provider, forward-auth domain mode, cookie shared via `auth.remote.cookie_domain`). See `docs/configuration.md` |

## Secrets

| Mode | Encryption | Setup | Use case |
|------|-----------|-------|----------|
| `quickstart` | None (plaintext) | Zero config | Development, testing, single-admin setups |
| `sops` | AGE encryption | `make secrets-init` | Production, multi-admin, version-controlled secrets |
