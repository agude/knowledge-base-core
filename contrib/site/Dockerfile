# syntax=docker/dockerfile:1.7
FROM ghcr.io/astral-sh/uv:0.12.18 AS uv

FROM node:22.22.0-bookworm-slim

ARG BUILDER_UID=1100
ARG BUILDER_GID=1100
ARG QUARTZ_VERSION=v5.3.1

ENV HOME=/tmp/kb-home \
    PATH=/tmp/kb-project/.venv/bin:/usr/local/bin:/usr/bin:/bin \
    UV_CACHE_DIR=/tmp/uv-cache \
    BARE_REPO=/repo/content.git \
    OUTPUT_DIR=/output

RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        bash \
        ca-certificates \
        git \
        mawk \
        python3 \
        python3-venv \
        tar \
        util-linux \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock README.md LICENSE.md /tmp/kb-project/
COPY contrib/site/build.sh contrib/site/quartz.config.ts \
    contrib/site/quartz.config.yaml contrib/site/quartz.layout.ts /tmp/site-context/

RUN git clone --quiet --depth 1 --branch "$QUARTZ_VERSION" \
        https://github.com/jackyzha0/quartz.git /opt/quartz \
    && cp /tmp/site-context/quartz.config.yaml /opt/quartz/quartz.config.yaml \
    && cp /tmp/site-context/quartz.config.ts /opt/quartz/quartz.ts \
    && cp /tmp/site-context/quartz.layout.ts /opt/quartz/quartz.layout.ts \
    && cd /opt/quartz \
    && npm ci --no-audit --no-fund \
    && npm run install-plugins

COPY contrib/site/dist/ /tmp/site-context/dist/

RUN <<'BASH'
#!/bin/bash
set -euo pipefail
shopt -s nullglob
wheels=(/tmp/site-context/dist/*.whl)
if (( ${#wheels[@]} != 1 )); then
    printf "builder image: expected exactly one wheel in contrib/site/dist/, found %d\n" \
        "${#wheels[@]}" >&2
    exit 1
fi
uv sync --project /tmp/kb-project --locked --no-dev --no-install-project \
    --python /usr/bin/python3 --no-progress
uv pip install --python /tmp/kb-project/.venv/bin/python --no-deps "${wheels[0]}"
test "$BUILDER_UID" -gt 0
test "$BUILDER_GID" -ge 0
mkdir -p "$HOME" "$OUTPUT_DIR" /repo
chown "$BUILDER_UID:$BUILDER_GID" "$HOME" "$OUTPUT_DIR"
chown -R "$BUILDER_UID:$BUILDER_GID" /opt/quartz
git config --system --add safe.directory "$BARE_REPO"
chmod 0755 /tmp/site-context/build.sh
BASH

WORKDIR /opt/quartz
VOLUME ["/output"]
USER ${BUILDER_UID}:${BUILDER_GID}
ENTRYPOINT ["/bin/bash", "/tmp/site-context/build.sh"]
