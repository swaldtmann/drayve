#!/usr/bin/env bash
# molecule-gate-scenario.sh — run one release-gate scenario with `molecule test`,
# restarting it ONCE if (and only if) it failed in the `create` phase.
#
# Why: create (VM start, Incus agent, cloud-init) fails now and then for
# infrastructure reasons (agent connection drop, rc 255). A fresh VM fixes
# that; a failure in converge/idempotence/verify is a real finding and stays red
# at once. Pairs with the VM console log that create.yml saves on failure.
#
# The failing phase is taken from the FIRST "[<scenario> > <phase>] Executed: Failed"
# line of molecule's output (molecule 26.x, ANSI colour codes stripped first; it
# runs its own cleanup/destroy after a failure, so only the first one counts).
# Format source: output of `molecule test` with molecule 26.12.0 (logger.py
# section_logger, ansi_output.py). A CRITICAL line alone is no signal (molecule
# prints a harmless one at the start of every run). Unknown phase = no retry.
# The retry is marked in the log as "RETRY-INFRA <scenario>".
#
# Exit code: that of the last `molecule test`.
# Usage: scripts/molecule-gate-scenario.sh <scenario>
#   MOLECULE_CMD   molecule binary (default: molecule)
set -u

scenario="${1:-}"
[ -n "$scenario" ] || { echo "usage: $0 <scenario>" >&2; exit 64; }
molecule="${MOLECULE_CMD:-molecule}"

log=$(mktemp)
trap 'rm -f "$log"' EXIT

failed_phase() {
  awk '
    { gsub(/\033\[[0-9;]*m/, "") }
    /\[[^] ]+ > [a-z_]+\] Executed: Failed/ {
      s = $0; sub(/.*> /, "", s); sub(/\].*/, "", s); print s; exit
    }
  ' "$1"
}

run_test() {
  "$molecule" test -s "$scenario" 2>&1 | tee "$log"
  return "${PIPESTATUS[0]}"
}

run_test
rc=$?
[ "$rc" -eq 0 ] && exit 0

phase=$(failed_phase "$log")
if [ "$phase" != create ]; then
  exit "$rc"
fi

echo "RETRY-INFRA ${scenario}: failed in phase create (rc ${rc}), cleaning up and restarting the scenario once"
"$molecule" destroy -s "$scenario" || echo "RETRY-INFRA ${scenario}: cleanup returned rc $?, continuing"
run_test
rc=$?
if [ "$rc" -eq 0 ]; then
  echo "RETRY-INFRA ${scenario}: second run green"
else
  echo "RETRY-INFRA ${scenario}: second run failed too (rc ${rc}), staying red"
fi
exit "$rc"
