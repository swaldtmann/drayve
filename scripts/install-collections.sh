#!/usr/bin/env bash
# Install the collections from ansible/requirements.yml. If Ansible Galaxy is
# down (503 for days in December 2026), take the newest release tag of each
# collection from its GitHub repository instead.
set -euo pipefail

req="${1:-ansible/requirements.yml}"
galaxy="${ANSIBLE_GALAXY:-ansible-galaxy}"

if "$galaxy" collection install -r "$req"; then
  exit 0
fi

echo "install-collections: Galaxy failed, falling back to GitHub" >&2
names="$(sed -nE 's/^[[:space:]]*-[[:space:]]*name:[[:space:]]*([a-z_]+\.[a-z_]+)[[:space:]]*$/\1/p' "$req")"
[ -n "$names" ] || { echo "install-collections: no collections in $req" >&2; exit 1; }

for name in $names; do
  url="https://github.com/ansible-collections/${name}.git"
  tag="$(git ls-remote --tags --refs "$url" \
    | sed -nE 's#.*refs/tags/([0-9]+\.[0-9]+\.[0-9]+)$#\1#p' | sort -t. -k1,1n -k2,2n -k3,3n | tail -1)"
  [ -n "$tag" ] || { echo "install-collections: no release tag for $name" >&2; exit 1; }
  # --no-deps: resolving dependencies would ask Galaxy again
  "$galaxy" collection install --no-deps "git+${url},${tag}"
done
