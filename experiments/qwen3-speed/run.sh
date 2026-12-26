#!/usr/bin/env bash
# Measure how fast the Qwen3 voices are on this computer's graphics card.
# It uses its own folders, so the audiobook app is not changed.
set -euo pipefail
cd "$(dirname "$0")"

# The same PyTorch as ../../install.sh. Qwen3 needs other library versions than the app,
# so it gets its own environment.
AMD_INDEX="https://stable.repo.amd.com/rocm/whl-next/"
TORCH="torch[device-gfx1100]==2.15.0+rocm10.2.0"
python=.venv/bin/python

command -v uv >/dev/null || { echo "Missing: uv. See https://docs.astral.sh/uv/getting-started/installation/"; exit 1; }

if [ ! -e .venv/ready ]; then
    echo "Installing the test. This is a large download the first time."
    uv venv --clear --python 3.12 .venv
    uv pip install --python "$python" pip
    "$python" -m pip install --index-url "$AMD_INDEX" "$TORCH"
    uv pip install --python "$python" "qwen-tts==0.1.1" "torchaudio>=2.11"
    touch .venv/ready
fi
"$python" speed.py "$@"
