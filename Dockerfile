# The app with everything it needs, except the voice models. Build it with ./docker-setup.sh.
FROM ubuntu:24.04
LABEL app=audiobook-maker

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates ffmpeg libatomic1 python3-venv \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir uv
ENV VIRTUAL_ENV=/opt/venv PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 UV_LINK_MODE=copy

# These large steps come before the app itself, so that an update does not download them again.
# The downloads are kept until the app works, so that a failed try does not start over. docker-setup.sh then removes them.
# PyTorch 2.16 removed a function the Kokoro library needs, so stay on 2.15. Keep this the same as in install.sh.
ARG GPU=0
RUN --mount=type=cache,target=/root/.cache/pip [ "$GPU" = 0 ] || pip install \
        --index-url https://stable.repo.amd.com/rocm/whl-next/ "torch[device-gfx1100]==2.15.0+rocm10.2.0"
COPY pyproject.toml /app/
RUN --mount=type=cache,target=/root/.cache/uv if [ "$GPU" = 0 ]; then uv pip install -r /app/pyproject.toml; else \
        uv pip install -r /app/pyproject.toml --extra gpu \
        https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl; fi

COPY audiobook_maker /app/audiobook_maker
RUN uv pip install --no-cache --no-deps /app

ENTRYPOINT ["audiobook-maker"]
CMD ["--no-browser"]
