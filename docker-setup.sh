#!/usr/bin/env bash
# Build and start audiobook-maker in Docker. Run it again after an update; your books and settings stay.
#   ./docker-setup.sh                      audiobooks go where they went before, or in ~/Audiobooks
#   ./docker-setup.sh /mnt/disk/audiobooks audiobooks go in this folder
set -euo pipefail
cd "$(dirname "$0")"

if [ "$(id -u)" = 0 ]; then
    echo "Run this without sudo. It asks for your password when Docker needs it."
    exit 1
fi
command -v curl >/dev/null || { echo "Missing: curl. Install it with: sudo apt install curl"; exit 1; }
command -v docker >/dev/null || { echo "Missing: Docker. See https://docs.docker.com/engine/install/"; exit 1; }
if ! docker compose version >/dev/null 2>&1 || ! docker buildx version >/dev/null 2>&1; then
    echo "Docker is missing its Compose or Buildx part. Install them with one of these:"
    echo "    sudo apt install docker-compose-v2 docker-buildx              # Docker from Ubuntu"
    echo "    sudo apt install docker-compose-plugin docker-buildx-plugin   # Docker from docker.com"
    exit 1
fi
docker=(docker)
docker info >/dev/null 2>&1 || docker=(sudo docker)

address=http://localhost:8765
if curl -s "$address/api/state" >/dev/null && [ -z "$("${docker[@]}" ps -q --filter name=^audiobook-maker$)" ]; then
    echo "The app is already running in a terminal. Stop it there with Ctrl+C, then run this again."
    exit 1
fi

data=${XDG_DATA_HOME:-$HOME/.local/share}
models=${HF_HOME:-$HOME/.cache/huggingface}
cache=${XDG_CACHE_HOME:-$HOME/.cache}/audiobook-maker
settings=$data/audiobook-maker/settings.json
audiobooks=${1:-}
if [ -z "$audiobooks" ] && [ -e "$settings" ]; then
    audiobooks=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("output_folder", ""))' "$settings")
fi
audiobooks=${audiobooks:-$HOME/Audiobooks}
audiobooks=${audiobooks/#\~/$HOME}
power=$data/audiobook-maker/power
mkdir -p "$power" "$models" "$cache" "$audiobooks"
audiobooks=$(cd "$audiobooks" && pwd)

files=compose.yaml
kfd_group=0
render_group=0
if [ -e /dev/kfd ]; then
    files=compose.yaml:compose.gpu.yaml
    kfd_group=$(stat -c %g /dev/kfd)
    cards=(/dev/dri/renderD*)
    render_group=$(stat -c %g "${cards[0]}")
    # Compose refuses the same group twice, so repeat a harmless one instead: your own.
    [ "$render_group" != "$kfd_group" ] || render_group=$(id -g)
else
    echo "The AMD driver is not active (/dev/kfd is missing), so the app will use the CPU."
fi

# Single quotes keep spaces and dollar signs in folder names as they are.
cat > .env <<END
COMPOSE_FILE='$files'
USER_ID=$(id -u)
GROUP_ID=$(id -g)
USER_NAME='$(id -un)'
HOME_FOLDER='$HOME'
DATA='$data'
MODELS='$models'
CACHE='$cache'
AUDIOBOOKS='$audiobooks'
KFD_GROUP=$kfd_group
RENDER_GROUP=$render_group
END

# "Turn off the computer afterwards" needs a small helper outside Docker.
units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
mkdir -p "$units"
cat > "$units/audiobook-maker-power.path" <<END
[Unit]
Description=Wait until Audiobook Maker asks to turn off the computer

[Path]
PathChanged=$power/power-off

[Install]
WantedBy=default.target
END
cat > "$units/audiobook-maker-power.service" <<END
[Unit]
Description=Turn off the computer for Audiobook Maker

[Service]
Type=oneshot
ExecStart=/bin/sh "$PWD/docker/power-off.sh" "$power"
END
rm -f "$power/power-off"
if ! { systemctl --user daemon-reload && systemctl --user enable audiobook-maker-power.path \
        && systemctl --user restart audiobook-maker-power.path; } 2>/dev/null; then
    echo "The helper that turns off the computer could not be started. Everything else works without it."
fi

echo "Building the app. The first time, this downloads several GB."
"${docker[@]}" compose build
echo "Testing the voice..."
"${docker[@]}" compose run --rm audiobook-maker --check
"${docker[@]}" compose up -d
"${docker[@]}" image prune -f --filter label=app=audiobook-maker >/dev/null  # the version before this one
# Docker also keeps the downloads, and the steps that older versions were built with. The steps of this version are
# "shared" with the app itself, so they take no extra space and make the next update quick. Leave other programs alone.
steps='GPU. = 0 .*rocm/whl-next|/app/pyproject.toml --extra gpu|--no-deps /app|COPY audiobook_maker /app/audiobook_maker'
unused=$("${docker[@]}" buildx du --verbose 2>/dev/null | STEPS=$steps awk 'BEGIN { RS = "" }
    /\nShared:[ \t]*false/ && $0 ~ ENVIRON["STEPS"] { ids = ids (ids ? "|" : "") $2 } END { print ids }') || unused=
if [ -n "$unused" ]; then
    "${docker[@]}" buildx prune -f --filter "id~=\"^($unused)\$\"" | awk '/^Total/ { print "Removed what older versions left behind in Docker: " $NF }' || true
fi

for _ in $(seq 60); do
    curl -s "$address/api/state" >/dev/null && ready=1 && break
    sleep 1
done
if [ -z "${ready:-}" ]; then
    echo "The app did not start. This is what it says:"
    "${docker[@]}" compose logs --tail 20
    exit 1
fi
if [ -n "${1:-}" ]; then
    curl -s -o /dev/null -X PATCH -H "Content-Type: application/json" "$address/api/settings" \
        -d "$(python3 -c 'import json, sys; print(json.dumps({"output_folder": sys.argv[1]}))' "$audiobooks")"
fi
echo "Done. The app runs at $address, and starts again by itself when you turn on the computer."
xdg-open "$address" >/dev/null 2>&1 || true
