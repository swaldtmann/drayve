# Testing with Molecule

The scenarios under `molecule/` (`auth-none`,
`authentik`, `authentik-ldap`, `backup`, `backup-kedge`, `basic`, `integration`,
`light`, `monitoring-centre`, `sops`, `upgrade`) converge the roles on a real VM, check idempotence, verify with
Testinfra and tear the VM down again.

Where the VM comes from is chosen by one environment variable,
`DRAYVE_MOLECULE_DRIVER`. The driver part of the configuration lives in one
place, `.config/molecule/config.yml` (Molecule loads it automatically from the
repository root); the scenario files only hold what is specific to the
scenario.

| `DRAYVE_MOLECULE_DRIVER` | Test host | Needs |
|--------------------------|-----------|-------|
| unset / `default` | local Incus VM (Ubuntu 24.04, 2 vCPU / 4 GiB / 20 GiB) | `incus` CLI + access to an Incus daemon |
| `molecule_hetznercloud` | Hetzner Cloud server (`cx23`, `nbg1`) | `HCLOUD_TOKEN`, costs money |

## Incus (default)

Requirements:

- the `incus` CLI on the machine that runs Molecule, with permission to talk to
  the daemon (member of `incus-admin`, or root); `incus list` must work
- the image `images:ubuntu/24.04/cloud` (pulled on first use, or cached)
- a bridge with DHCP and outbound NAT (the roles install Docker and pull images)
- the machine running Molecule must be able to reach the VM's bridge address
  on port 22 — Molecule connects over plain SSH as `root`, like on Hetzner

```bash
molecule test -s basic     # any scenario name from the list above
make test-integration      # shortcuts exist for some scenarios (make help)
```

How it works: `.config/molecule/default/create.yml` starts one VM per platform
(`incus launch --vm`), passes a per-run SSH key through cloud-init (root login),
waits for the Incus agent, cloud-init and the VM's IPv4 address, and records
the address in Molecule's instance config. `destroy.yml` deletes the VMs of
the instance config **and** every VM labelled with the scenario's namespace
(`user.drayve_molecule_ns`), so an aborted run is cleaned up by the next
`molecule destroy` or `molecule test`.

Instance names are `dm-<run id>-test-<scenario>`; the Molecule inventory host
stays `test-<scenario>` as on Hetzner.

Tunables (all optional):

| Variable | Default | Meaning |
|----------|---------|---------|
| `DRAYVE_MOLECULE_INCUS_IMAGE` | `images:ubuntu/24.04/cloud` | image to launch |
| `DRAYVE_MOLECULE_INCUS_CPUS` | `2` | `limits.cpu` |
| `DRAYVE_MOLECULE_INCUS_MEMORY` | `4GiB` | `limits.memory` |
| `DRAYVE_MOLECULE_INCUS_DISK` | `20GiB` | root disk size |
| `DRAYVE_MOLECULE_REGISTRY_MIRROR` | empty (no mirror) | Docker Hub pull-through cache for the test VMs (`docker_registry_mirrors`, space-separated for several). The CI workflows set `http://10.250.0.1:5000`, the persistent cache on the CI host (reached through the runner VM's NAT). Applies to every scenario via `.config/molecule/config.yml`. `scripts/list-ci-images.py` lists the images to warm it with |
| `DRAYVE_MOLECULE_GHCR_MIRROR` | empty (no mirror) | `ghcr.io` pull-through cache for the test VMs. Feeds `docker_registry_hosts` (`{"ghcr.io": <url>}`), which the docker role turns into `/etc/docker/certs.d/ghcr.io/hosts.toml` (containerd hosts format: mirror first, `ghcr.io` as fallback). Needs the containerd image store (default for fresh Docker Engine 29 installs). The CI workflows set `http://10.250.0.1:5001` |
| `RESOURCE_NAMESPACE` | hash of the scenario directory | label used by `destroy` to find leftovers (same variable the Hetzner driver reads) |

A platform entry may override `cpus`, `memory` and `disk` (`basic` and `light`
use 4 / `8GiB`, matching their `cx33` Hetzner type).

Debugging a failed run: do **not** destroy first (`molecule test --destroy=never`
keeps the VM after a failure). Then the VM is still running:

```bash
incus list user.drayve_molecule_ns=<namespace>   # find it (dm-*)
incus exec dm-<id>-test-<scenario> -- bash       # shell without SSH
ssh -i ~/.ansible/tmp/molecule.*.<scenario>/ssh_key root@<address>
```

Leftovers without Molecule state (e.g. a wiped workspace):
list them with `incus list dm- -c n -f csv` and remove with
`incus delete --force <name>`.

## Hetzner Cloud

```bash
cp .env.test.example .env.test       # add HCLOUD_TOKEN
export DRAYVE_MOLECULE_DRIVER=molecule_hetznercloud
molecule test -s basic
```

With this value Molecule uses the `molecule-hetznercloud` plugin's own
create/destroy playbooks (the paths in the base config do not exist for it, so
Molecule falls back to the driver's). Each scenario creates a server named
`<namespace>-test-<scenario>` and deletes it at the end.

Switching the driver for a scenario that already has Molecule state needs
`molecule reset -s <scenario>` first; Molecule refuses to change drivers
silently (state lives in `~/.ansible/tmp/molecule.*.<scenario>`).

## The `upgrade` scenario

`molecule test -s upgrade` (or `make test-upgrade`) tests the step a fresh-install
scenario cannot: an existing host moving to the working tree. `prepare` converges
the roles of an older release (a git tag), `converge` runs the working tree over
it, `idempotence` runs it again, `verify` checks that retired services are gone
(Promtail) and the new ones run (Alloy, Loki, Grafana, ...). Stack and variables
are those of `basic`. Origin: v0.10.1 passed the gate with fresh installs but broke
on an existing host with `no such service: alloy`.

The baseline tag comes from `DRAYVE_UPGRADE_FROM`. Unset, it is the release before the
current tag, or the newest release tag if HEAD is not a tag (`scripts/upgrade-from-tag.sh`).
`prepare` extracts the tree of that tag with `git archive` (roles read templates from
`config/` too) and converges its roles with a
nested `ansible-playbook` (`baseline-converge.yml`, roles path of the old tree, same
inventory); it records the tag in `/etc/drayve-upgrade-baseline`. The tag must exist
locally, so a shallow clone needs `git fetch origin tag <tag>` first.

```bash
DRAYVE_UPGRADE_FROM=v0.9.3 molecule test -s upgrade
```

In CI, `release-gate-matrix.yml` runs it in group g2 and fetches the tag before the
run. `release-gate-single.yml` takes the optional input `upgrade_from` (a tag).
A failure in `prepare` means the baseline itself did not converge; a failure in
`converge`, `idempotence` or `verify` is the upgrade.

## The `monitoring-centre` scenario

`molecule test -s monitoring-centre` (or `make test-monitoring-centre`) tests the log
intake of a monitoring centre with real requests, not only templates: light profile plus
a local Loki, `monitoring_loki_ingest_*` on, a throw-away login (bcrypt hash in
`molecule.yml`, plain password only in the test). Testinfra calls Traefik on the VM
(`curl --resolve <ingest-host>:443:127.0.0.1 -k`) and checks: push without or with a wrong
login 401, push with login 204 and the line found by a query inside the Docker network,
GET/other methods and path variants never 2xx, read paths (`query`, `labels`, `/ready`,
`/metrics`) 403 even with a valid login, no host port for Loki. The second half tests the
sender: Alloy has a WAL and points at `wal-sink`, a name that does not exist yet; the test
starts a container logging lines, checks that the WAL directory fills, then starts a Loki
with the network alias `wal-sink` and expects lines written before that moment to arrive.
Note: this delivery check also passes with Alloy's in-memory retries (about 8 minutes);
that the WAL is on is covered by the WAL-directory check and the rendered config.

## Role-level scenarios

`ansible/roles/common` and `ansible/roles/docker` have their own Molecule
scenario (`make test-role NAME=...`). They are not covered by the shared base
config and still use the Hetzner driver (`HCLOUD_TOKEN` required).

## Static checks (no VM)

```bash
make lint
make test-unit      # ansible syntax-check + pytest + bats
```

## CI failure notification (optional)

The workflow in `.gitea/workflows/test.yml` runs `scripts/notify-ci-failure.sh`
when a push to `main` is red. It needs the repo secret `SLACK_BOT_TOKEN` and the
repo variable `SLACK_CHANNEL` (Slack channel ID). There is no built-in channel:
without `SLACK_CHANNEL` the script exits non-zero with a message.

## Final release tag: skipping the repeated matrix

The release flow is `vX.Y.Z-rcN` -> full matrix -> CHANGELOG commit -> `vX.Y.Z`. The final
tag does not run the matrix a second time if `scripts/release-gate-decide.py` finds that ALL of
this holds:

- the tag is final (`vX.Y.Z`, no suffix) and an rc tag of the same version exists (the highest
  one counts, numerically: `rc10` > `rc9`);
- that rc commit is an ancestor of the final commit;
- the diff rc..final touches documentation only: `CHANGELOG.md` and other `*.md` in the repo
  root, and everything under `docs/` (a rename counts with both paths);
- the gate run of exactly that rc commit succeeded for **both** groups g1 and g2. Source: the
  commit statuses Forgejo Actions writes per job, context
  `<workflow name> / molecule (<scenarios>, g1) (push)`, read with
  `GET /api/v1/repos/{owner}/{repo}/commits/{sha}/status` and the automatic job token. A status
  that is missing, pending, failed, skipped or cancelled is not green; the mere existence of the
  rc tag proves nothing.

Any doubt runs the full matrix: API unreachable or broken JSON, no history in the checkout,
an unknown path in the diff, any error in the script. An rc tag always runs the full matrix.
The decision and its reason (rc tag, commit, changed files) are printed in the job log, step
"Decide whether the final tag may skip the matrix". A skipped run still shows both jobs
as green, with all other steps skipped.

**Forcing the full run for a final tag:** dispatch the workflow on the tag ref
(`workflow_dispatch`, `groups=all`; see the header of `release-gate-matrix.yml` for the API
call). `workflow_dispatch` never skips, it runs what was selected.

Run the script's tests: `uv run --with pyyaml --with pytest --with pytest-cov python -m pytest
tests/python/test_release_gate_decide.py --cov=scripts --cov-report=term-missing`.

## Self-hosted CI

How the CI runner is built and what the workflows run: [ci-self-hosted.md](ci-self-hosted.md).
