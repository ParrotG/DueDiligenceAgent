#!/usr/bin/env sh
# Write the root .env used by docker compose for variable substitution:
# host user/group ids (so ./data stays writable from the host) and the docker socket group.
set -eu
cd "$(dirname "$0")/.."
SOCK=/var/run/docker.sock
DOCKER_GID=$(stat -c %g "$SOCK" 2>/dev/null || echo 0)
cat > .env <<EOT
HOST_UID=$(id -u)
HOST_GID=$(id -g)
DOCKER_GID=$DOCKER_GID
EOT
mkdir -p data
echo "wrote .env:"; cat .env
