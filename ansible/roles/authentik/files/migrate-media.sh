#!/bin/sh
# Replace the image's symlink /data/media -> /media by a real directory inside the /data volume.
#
# Why: the authentik image (up to 2026.8.x) creates `/data/media -> /media`; /media lies in the container
# layer, the named volume only holds the symlink. Everything written to /data/media dies with the container
# (goauthentik/authentik#20270, fixed upstream by #24351, milestone 2027.2). Same layout as upstream's own
# compose file, which bind-mounts ./data:/data (there /data/media is a real directory).
#
# Runs as root inside a running authentik container (`docker exec -i -u 0 <ctr> sh -s < migrate-media.sh`).
# Idempotent: prints "unchanged" if /data/media already exists as a non-symlink, else "migrated".
# Can be dropped once every site runs an image without the symlink (>= 2027.2) and this ran once.
set -eu

tmp=/data/.media-migrate

if [ -d /data/media ] && [ ! -L /data/media ]; then
  echo unchanged
  exit 0
fi

# owner of the volume root = the image's authentik user (1000:1000), not guessed
owner=$(stat -c '%u:%g' /data)

if [ -L /data/media ]; then
  # copy first (same volume, so the final mv is a rename), remove the symlink only afterwards
  rm -rf "$tmp"
  mkdir "$tmp"
  if [ -d /media ]; then cp -a /media/. "$tmp"/; fi
  rm /data/media
fi

# an interrupted earlier run leaves "$tmp" behind and no /data/media: pick it up
if [ -d "$tmp" ]; then mv "$tmp" /data/media; else mkdir /data/media; fi
chown "$owner" /data/media
chmod 755 /data/media
echo migrated
