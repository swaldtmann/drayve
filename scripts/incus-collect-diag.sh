#!/usr/bin/env bash
# incus-collect-diag.sh — save the console log and the instance info of Incus
# VMs, to be called BEFORE a failed `create` deletes them.
#
# For each VM name argument it runs `incus console <vm> --show-log` and
# `incus info <vm>`, prints both to stdout (so they land in the job log) and, if
# DRAYVE_MOLECULE_DIAG_DIR is set, also writes them to
# $DRAYVE_MOLECULE_DIAG_DIR/<vm>.diag.txt. Diagnostics only: it never fails
# (a missing incus, a failing incus call or an unwritable directory are
# reported in the output; the exit code is always 0).
#
# Usage: scripts/incus-collect-diag.sh <vm> [<vm>...]
set -u

diag_dir="${DRAYVE_MOLECULE_DIAG_DIR:-}"

for vm in "$@"; do
  out="===== incus console ${vm} --show-log ====="$'\n'
  out+="$(incus console "$vm" --show-log 2>&1 || echo "(incus console failed, rc $?)")"$'\n'
  out+="===== incus info ${vm} ====="$'\n'
  out+="$(incus info "$vm" 2>&1 || echo "(incus info failed, rc $?)")"$'\n'
  out+="===== end diagnostics ${vm} ====="
  printf '%s\n' "$out"
  if [ -n "$diag_dir" ]; then
    if mkdir -p "$diag_dir" 2>/dev/null && printf '%s\n' "$out" > "${diag_dir}/${vm}.diag.txt" 2>/dev/null; then
      echo "diagnostics saved to ${diag_dir}/${vm}.diag.txt"
    else
      echo "could not write diagnostics to ${diag_dir}/${vm}.diag.txt"
    fi
  fi
done
exit 0
