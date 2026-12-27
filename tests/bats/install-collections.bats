#!/usr/bin/env bats
# scripts/install-collections.sh: Galaxy first, GitHub release tags as fallback.

setup() {
  SCRIPT="$BATS_TEST_DIRNAME/../../scripts/install-collections.sh"
  LOG="$BATS_TEST_TMPDIR/calls"
  BIN="$BATS_TEST_TMPDIR/bin"
  mkdir -p "$BIN"
  printf 'collections:\n  - name: community.general\n  - name: ansible.posix\n' > "$BATS_TEST_TMPDIR/req.yml"
  cat > "$BIN/ansible-galaxy" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$LOG"
case "$*" in *"-r "*) exit "${GALAXY_RC:-0}" ;; esac
EOF
  cat > "$BIN/git" <<'EOF'
#!/usr/bin/env bash
[ -n "${NO_TAGS:-}" ] && exit 0
printf 'a\trefs/tags/9.9.0\nb\trefs/tags/14.1.0\nc\trefs/tags/15.0.0-beta1\n'
EOF
  chmod +x "$BIN"/*
  export LOG PATH="$BIN:$PATH"
}

@test "Galaxy works: one call, no fallback" {
  run bash "$SCRIPT" "$BATS_TEST_TMPDIR/req.yml"
  [ "$status" -eq 0 ]
  [ "$(wc -l < "$LOG" | tr -d ' ')" -eq 1 ]
}

@test "Galaxy down: every collection from GitHub at the newest release tag" {
  GALAXY_RC=1 run bash "$SCRIPT" "$BATS_TEST_TMPDIR/req.yml"
  [ "$status" -eq 0 ]
  grep -qxF 'collection install --no-deps git+https://github.com/ansible-collections/community.general.git,14.1.0' "$LOG"
  grep -qxF 'collection install --no-deps git+https://github.com/ansible-collections/ansible.posix.git,14.1.0' "$LOG"
}

@test "Galaxy down and no release tag: fails" {
  GALAXY_RC=1 NO_TAGS=1 run bash "$SCRIPT" "$BATS_TEST_TMPDIR/req.yml"
  [ "$status" -ne 0 ]
}
