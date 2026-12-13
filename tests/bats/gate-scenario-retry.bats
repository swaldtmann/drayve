#!/usr/bin/env bats
# Tests for scripts/molecule-gate-scenario.sh (single create-phase retry of a
# release-gate scenario) and scripts/incus-collect-diag.sh (console log + info
# of a VM before it is deleted).
#
# `molecule` and `incus` are replaced by fake executables on PATH; no VM, no
# molecule installation is needed.
#
# Run: bats tests/bats/gate-scenario-retry.bats

GATE="${BATS_TEST_DIRNAME}/../../scripts/molecule-gate-scenario.sh"
DIAG="${BATS_TEST_DIRNAME}/../../scripts/incus-collect-diag.sh"

setup() {
    TMP=$(mktemp -d)
    mkdir -p "${TMP}/bin"
    export TMP
    export CALLS="${TMP}/calls"
    : > "$CALLS"
    export PATH="${TMP}/bin:${PATH}"
    # Fake molecule: `test` replays the next canned output file, `destroy` is logged.
    cat > "${TMP}/bin/molecule" <<'EOS'
#!/usr/bin/env bash
echo "molecule $*" >> "$CALLS"
if [ "$1" = destroy ]; then exit "${DESTROY_RC:-0}"; fi
n=$(grep -c '^molecule test' "$CALLS")
cat "${TMP}/run${n}.out"
exit "$(cat "${TMP}/run${n}.rc")"
EOS
    chmod +x "${TMP}/bin/molecule"
}

teardown() {
    rm -rf "$TMP"
}

# canned <n> <rc> <phase-that-fails|none>: canned molecule output in the REAL
# molecule 26.x format (captured from `molecule test` of molecule 26.12.0, ANSI
# codes included as in a piped CI log): "INFO     [<s> > <phase>] Executing",
# failure = a CRITICAL ansible line, then
# "ERROR    [<s> > <phase>] <ESC>[31mExecuted: Failed<ESC>[0m", then molecule's
# automatic cleanup/destroy. A harmless CRITICAL line (default scenario glob)
# opens every run, like in the real log.
canned() {
    local n=$1 rc=$2 phase=$3 p esc=$'\033'
    {
        echo "CRITICAL 'molecule/default/molecule.yml' glob failed.  Exiting."
        for p in dependency cleanup destroy syntax create prepare converge idempotence verify cleanup destroy; do
            echo "INFO     [s1 > $p] Executing"
            if [ "$p" = "$phase" ]; then
                echo "CRITICAL Ansible return code was 2, command was: ansible-playbook ..."
                echo "ERROR    [s1 > $p] ${esc}[31mExecuted: Failed${esc}[0m"
                echo "WARNING  [s1 > $p] An error occurred during the test sequence action: '$p'. Cleaning up."
                echo "INFO     [s1 > destroy] Executing"
                echo "INFO     [s1 > destroy] Executed: Successful"
                break
            fi
            echo "INFO     [s1 > $p] Executed: Successful"
        done
    } > "${TMP}/run${n}.out"
    echo "$rc" > "${TMP}/run${n}.rc"
}

tests_run() { grep -c '^molecule test' "$CALLS" || true; }

@test "gate: scenario green on first try -> rc 0, one run, no marker" {
    canned 1 0 none
    run "$GATE" s1
    [ "$status" -eq 0 ]
    [ "$(tests_run)" -eq 1 ]
    [[ "$output" != *RETRY-INFRA* ]]
}

@test "gate: create fails once, second run green -> rc 0, destroy between, marker in log" {
    canned 1 1 create
    canned 2 0 none
    run "$GATE" s1
    [ "$status" -eq 0 ]
    [ "$(tests_run)" -eq 2 ]
    [[ "$output" == *"RETRY-INFRA s1"* ]]
    # order: test, destroy, test
    [ "$(sed -n 2p "$CALLS")" = "molecule destroy -s s1" ]
    [ "$(sed -n 3p "$CALLS")" = "molecule test -s s1" ]
}

@test "gate: create fails twice -> rc 1 (molecule's rc), exactly two runs" {
    canned 1 1 create
    canned 2 1 create
    run "$GATE" s1
    [ "$status" -eq 1 ]
    [ "$(tests_run)" -eq 2 ]
    [[ "$output" == *"RETRY-INFRA s1"* ]]
}

@test "gate: converge fails -> red at once, no retry, no marker" {
    canned 1 2 converge
    run "$GATE" s1
    [ "$status" -eq 2 ]
    [ "$(tests_run)" -eq 1 ]
    [[ "$output" != *RETRY-INFRA* ]]
}

@test "gate: verify fails -> red at once, no retry" {
    canned 1 2 verify
    run "$GATE" s1
    [ "$status" -ne 0 ]
    [ "$(tests_run)" -eq 1 ]
}

@test "gate: idempotence fails -> red at once, no retry" {
    canned 1 2 idempotence
    run "$GATE" s1
    [ "$status" -ne 0 ]
    [ "$(tests_run)" -eq 1 ]
}

@test "gate: failure with unknown phase -> no retry (conservative)" {
    printf 'something broke\n' > "${TMP}/run1.out"
    echo 1 > "${TMP}/run1.rc"
    run "$GATE" s1
    [ "$status" -eq 1 ]
    [ "$(tests_run)" -eq 1 ]
}

@test "gate: failing destroy between the runs does not stop the retry" {
    canned 1 1 create
    canned 2 0 none
    DESTROY_RC=1 run "$GATE" s1
    [ "$status" -eq 0 ]
    [ "$(tests_run)" -eq 2 ]
}

@test "gate: a CRITICAL line outside a failed phase does not trigger a retry" {
    printf "CRITICAL 'molecule/default/molecule.yml' glob failed.  Exiting.\nINFO     [s1 > converge] Executing\n" > "${TMP}/run1.out"
    echo 1 > "${TMP}/run1.rc"
    run "$GATE" s1
    [ "$status" -eq 1 ]
    [ "$(tests_run)" -eq 1 ]
}

@test "gate: no scenario argument -> usage error rc 64" {
    run "$GATE"
    [ "$status" -eq 64 ]
}

# ---- incus-collect-diag.sh ------------------------------------------------

fake_incus() {
    cat > "${TMP}/bin/incus" <<'EOS'
#!/usr/bin/env bash
echo "incus $*" >> "$CALLS"
if [ -n "${INCUS_FAIL:-}" ]; then echo "Error: instance not found" >&2; exit 1; fi
case "$1" in
    console) echo "CONSOLE-LOG-OF-$2" ;;
    info)    echo "INFO-OF-$1-$2" ;;
esac
EOS
    chmod +x "${TMP}/bin/incus"
}

@test "diag: runs 'console --show-log' and 'info', prints and saves both" {
    fake_incus
    DRAYVE_MOLECULE_DIAG_DIR="${TMP}/diag" run "$DIAG" vm-a
    [ "$status" -eq 0 ]
    grep -qx "incus console vm-a --show-log" "$CALLS"
    grep -qx "incus info vm-a" "$CALLS"
    [[ "$output" == *CONSOLE-LOG-OF-vm-a* ]]
    [[ "$output" == *INFO-OF-info-vm-a* ]]
    grep -q CONSOLE-LOG-OF-vm-a "${TMP}/diag/vm-a.diag.txt"
    grep -q INFO-OF-info-vm-a "${TMP}/diag/vm-a.diag.txt"
}

@test "diag: failing incus -> rc 0, error text is captured, no abort" {
    fake_incus
    INCUS_FAIL=1 DRAYVE_MOLECULE_DIAG_DIR="${TMP}/diag" run "$DIAG" vm-a
    [ "$status" -eq 0 ]
    grep -q "instance not found" "${TMP}/diag/vm-a.diag.txt"
}

@test "diag: missing incus binary -> rc 0" {
    PATH="/usr/bin:/bin" DRAYVE_MOLECULE_DIAG_DIR="${TMP}/diag" run "$DIAG" vm-a
    [ "$status" -eq 0 ]
}

@test "diag: unwritable diag dir -> still rc 0 and output on stdout" {
    fake_incus
    DRAYVE_MOLECULE_DIAG_DIR="/proc/nope/x" run "$DIAG" vm-a
    [ "$status" -eq 0 ]
    [[ "$output" == *CONSOLE-LOG-OF-vm-a* ]]
}

@test "diag: several VMs, one file each; no VM -> rc 0" {
    fake_incus
    DRAYVE_MOLECULE_DIAG_DIR="${TMP}/diag" run "$DIAG" vm-a vm-b
    [ "$status" -eq 0 ]
    [ -f "${TMP}/diag/vm-a.diag.txt" ]
    [ -f "${TMP}/diag/vm-b.diag.txt" ]
    run "$DIAG"
    [ "$status" -eq 0 ]
}
