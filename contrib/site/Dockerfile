FROM ghcr.io/astral-sh/uv:0.12.18 AS uv

FROM node:22.22.0-bookworm-slim AS quartz-build

ARG BUILDER_UID=1100
ARG BUILDER_GID=1100
ARG QUARTZ_VERSION=v5.3.1
ARG QUARTZ_COMMIT=5a740b3ae06569c5d67a911fcd58cb1353db8110

ENV HOME=/home/site-builder \
    UV_CACHE_DIR=/tmp/uv-cache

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
    && rm -rf /var/lib/apt/lists/* \
    && test "$BUILDER_UID" -gt 0 \
    && test "$BUILDER_GID" -gt 0 \
    && install -d -o "$BUILDER_UID" -g "$BUILDER_GID" \
        /home/site-builder /opt/quartz /tmp/kb-project /tmp/site-context

COPY --from=uv /uv /usr/local/bin/uv
COPY --chown=${BUILDER_UID}:${BUILDER_GID} pyproject.toml uv.lock README.md LICENSE.md /tmp/kb-project/
COPY --chown=${BUILDER_UID}:${BUILDER_GID} contrib/site/quartz.config.ts \
    contrib/site/quartz.config.yaml contrib/site/quartz.layout.ts /tmp/site-context/
COPY --chown=${BUILDER_UID}:${BUILDER_GID} contrib/site/dist/ /tmp/site-context/dist/

USER ${BUILDER_UID}:${BUILDER_GID}
RUN git clone --quiet --depth 1 --branch "$QUARTZ_VERSION" \
        https://github.com/jackyzha0/quartz.git /opt/quartz \
    && git -C /opt/quartz checkout --quiet --detach "$QUARTZ_COMMIT" \
    && test "$(git -C /opt/quartz rev-parse HEAD)" = "$QUARTZ_COMMIT" \
    && printf '%s\n' "$QUARTZ_COMMIT" > /opt/quartz/.quartz-commit \
    && cp /tmp/site-context/quartz.config.yaml /opt/quartz/quartz.config.yaml \
    && cp /tmp/site-context/quartz.config.ts /opt/quartz/quartz.ts \
    && cp /tmp/site-context/quartz.layout.ts /opt/quartz/quartz.layout.ts \
    && cd /opt/quartz \
    && npm ci --no-audit --no-fund \
    && npm run install-plugins \
    && rm -rf /opt/quartz/.git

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
BASH

FROM node:22.22.0-bookworm-slim AS builder

ARG BUILDER_UID=1100
ARG BUILDER_GID=1100

ENV HOME=/tmp/kb-home \
    PATH=/tmp/kb-project/.venv/bin:/usr/local/bin:/usr/bin:/bin \
    BARE_REPO=/repo/content.git \
    OUTPUT_DIR=/output

RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        bash \
        ca-certificates \
        git \
        mawk \
        python3 \
        tar \
        util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && test "$BUILDER_UID" -gt 0 \
    && test "$BUILDER_GID" -gt 0 \
    && mkdir -p /repo /output "$HOME" \
    && chown "$BUILDER_UID:$BUILDER_GID" /repo /output "$HOME"

COPY --from=quartz-build --chown=${BUILDER_UID}:${BUILDER_GID} /opt/quartz /opt/quartz
COPY --from=quartz-build --chown=${BUILDER_UID}:${BUILDER_GID} \
    /tmp/kb-project/.venv /tmp/kb-project/.venv
COPY --chmod=0755 contrib/site/build.sh /usr/local/bin/kb-site-build

WORKDIR /opt/quartz
VOLUME ["/output"]
USER ${BUILDER_UID}:${BUILDER_GID}
ENTRYPOINT ["/bin/bash", "/usr/local/bin/kb-site-build"]
