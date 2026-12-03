#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

die() { printf '%s\n' "$*" >&2; exit 1; }
if [[ ! -f .env ]]; then
    (umask 077; cp -- .env.example .env)
    die "Created .env. Fill in the server settings and run bash setup.sh again."
fi
chmod 600 .env

root=()
if (( EUID != 0 )); then
    root=(sudo)
fi

if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
    if (( EUID != 0 )); then
        command -v sudo >/dev/null || die "Docker installation requires root or sudo."
    fi
    [[ -r /etc/os-release ]] || die "Install Docker Engine and the Compose plugin first."
    . /etc/os-release
    case "$ID" in ubuntu|debian) ;; *) die "Automatic Docker installation supports Ubuntu and Debian. Install Docker Engine and the Compose plugin for this distribution first." ;; esac
    if command -v docker >/dev/null; then
        "${root[@]}" apt-get update
        "${root[@]}" apt-get install -y docker-compose-plugin ||
            die "Install the Compose plugin from the package source used by your existing Docker Engine."
    else
        codename=${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}
        [[ -n "$codename" ]] || die "Unable to determine the distribution release."
        "${root[@]}" apt-get update
        "${root[@]}" apt-get install -y ca-certificates curl
        "${root[@]}" install -m 0755 -d /etc/apt/keyrings
        "${root[@]}" curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
        "${root[@]}" chmod a+r /etc/apt/keyrings/docker.asc
        cat <<EOF | "${root[@]}" tee /etc/apt/sources.list.d/nepali-documents-docker.sources >/dev/null
Types: deb
URIs: https://download.docker.com/linux/$ID
Suites: $codename
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
        "${root[@]}" apt-get update
        "${root[@]}" apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
        "${root[@]}" systemctl enable --now docker
    fi
fi

docker_cmd=(docker)
if ! docker info >/dev/null 2>&1; then
    docker_cmd=("${root[@]}" docker)
    if ! "${docker_cmd[@]}" info >/dev/null 2>&1 && [[ -z "${DOCKER_HOST:-}${DOCKER_CONTEXT:-}" ]] && command -v systemctl >/dev/null; then
        "${root[@]}" systemctl start docker || true
    fi
    "${docker_cmd[@]}" info >/dev/null 2>&1 || die "Docker Engine is unreachable. Start the local Docker service and rerun."
fi
command -v curl >/dev/null || die "Install curl for the HTTPS readiness check and rerun."

compose() {
    "${docker_cmd[@]}" compose --env-file .env -f docker-compose.yml -f docker-compose.server.yml "$@"
}

compose config --quiet
compose build api web
settings=$(compose run --rm --no-deps bootstrap --check)
read -r site web_port proxy_mode <<< "$settings"
services=(api worker provider-worker dispatcher web)
if [[ "$proxy_mode" == bundled ]]; then
    services+=(proxy)
else
    compose --profile bundled-proxy stop proxy
fi
compose up -d --no-build postgres redis
compose run --rm migrate
compose run --rm --no-deps bootstrap
compose up -d --no-build "${services[@]}"

printf 'Checking application readiness for %s\n' "$site"
check_url="http://127.0.0.1:$web_port/api/v1/health/ready"
args=(--noproxy '*' --max-time 5)
if [[ "$proxy_mode" == bundled ]]; then
    hostname=${site#https://}
    args+=(--resolve "$hostname:443:127.0.0.1")
    check_url="$site/api/v1/health/ready"
fi
for ((attempt=0; attempt<30; attempt++)); do
    status=$(curl "${args[@]}" --silent --output /dev/null --write-out '%{http_code}' "$check_url" || true)
    if [[ "$status" == 200 ]]; then
        if [[ "$proxy_mode" == external ]]; then
            printf 'Backend ready at http://127.0.0.1:%s. Route %s to that address through your existing proxy.\n' "$web_port" "$site"
        else
            printf 'Ready at %s\n' "$site"
        fi
        exit 0
    fi
    sleep 4
done
compose ps
die "Readiness check failed at $check_url. Check port bindings and Compose logs."
