#!/usr/bin/env bash
# Install audiobook-maker on Linux. Uses an AMD graphics card when possible, otherwise the CPU.
#   ./install.sh         graphics card (RX 7900 family) with CPU fallback
#   ./install.sh --cpu   CPU only, a much smaller download
set -euo pipefail
cd "$(dirname "$0")"

# PyTorch 2.16 removed a function the Kokoro library needs, so stay on 2.15.
AMD_INDEX="https://stable.repo.amd.com/rocm/whl-next/"
TORCH="torch[device-gfx1100]==2.15.0+rocm10.2.0"
SPACY_MODEL="https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"

missing=0
command -v uv >/dev/null || { echo "Missing: uv. See https://docs.astral.sh/uv/getting-started/installation/"; missing=1; }
command -v ffmpeg >/dev/null || { echo "Missing: ffmpeg. Install it with your package manager."; missing=1; }
[ "$missing" = 0 ] || exit 1

uv venv --clear --python 3.12 .venv
python=.venv/bin/python

gpu=0
if [ "${1:-}" != "--cpu" ]; then
    if [ ! -e /dev/kfd ]; then
        echo "The AMD driver is not active (/dev/kfd is missing). Installing for the CPU only."
    else
        if [ ! -r /dev/kfd ] || [ ! -w /dev/kfd ]; then
            echo "Your user may not use the graphics card yet. Run this, then restart the computer:"
            echo "    sudo usermod -a -G render,video $(id -un)"
        fi
        echo "Installing AMD's PyTorch. This is a large download."
        # Newer versions of uv refuse one of AMD's packages (its "amdclang++" command), so use pip for it.
        if uv pip install --python "$python" pip \
            && "$python" -m pip install --index-url "$AMD_INDEX" "$TORCH" \
            && uv pip install --python "$python" -e ".[gpu]" "$SPACY_MODEL"; then
            gpu=1
        else
            echo "The graphics card setup failed. Installing for the CPU only."
            uv venv --clear --python 3.12 .venv
        fi
    fi
fi
[ "$gpu" = 1 ] || uv pip install --python "$python" -e .

echo
echo "Testing the voice (the first run downloads the voice model)..."
.venv/bin/audiobook-maker --check
echo "Done. Try: .venv/bin/audiobook-maker book.epub --sample"
