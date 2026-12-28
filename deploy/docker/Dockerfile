# A rebuild of :latest takes main's newer image of the same Python 3.x or Node major, without a new release.
ARG NODE_IMAGE=node:26.15.1-trixie-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e
ARG PYTHON_IMAGE=python:3.14-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

# -------------------------
# Stage 1: Builder
# -------------------------
# Official Node image, not NodeSource's apt repo: no third-party repo or GPG key in the build.
# Must match the Python base's Debian release (trixie, glibc 2.41): the copied binaries use its libc.
FROM ${NODE_IMAGE} AS node

# -------------------------
# Stage 1a: Frontend bundle (BUILD platform, never emulated)
# -------------------------
# dist is architecture-independent JS/CSS, so this must NOT run under QEMU: on
# 2026-07-29 the arm64 leg of the release build sat at rolldown's "rendering
# chunks..." for 2h55m (its threaded Rust binding deadlocks under qemu-user)
# until the 6h job timeout. Pinned to $BUILDPLATFORM, one bundle serves both
# target arches. `npm ci` keeps optional native bindings strict per the lockfile.
FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM ${PYTHON_IMAGE} AS builder
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules

# Install build dependencies (Node.js arrives above). libcairo2-dev + cairo
# runtime libs are needed at build time for cairosvg, which rasterizes the
# holiday border SVGs to PNGs.
RUN set -eux; \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        ca-certificates gnupg gcc wget curl unzip p7zip-full tzdata jq git build-essential \
        libcairo2-dev pkg-config && \
    ln -sf ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && \
    ln -sf ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx && \
    node --version && npm --version && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy and install Python dependencies. Upgrade pip here, not in runtime-base:
# both runtimes copy this stage's site-packages, vendored certifi included.
COPY requirements.txt .
RUN pip3 install --no-cache-dir --upgrade "pip>=26.2.2" && \
    pip3 install --no-cache-dir -r requirements.txt

# Pinned, so a rebuild of a release keeps its rclone. Not named RCLONE_VERSION: rclone reads that as its --version flag.
# renovate: datasource=github-releases depName=rclone/rclone extractVersion=^v(?<version>.+)$
ARG PINNED_RCLONE_VERSION=1.76.1
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    ver="v${PINNED_RCLONE_VERSION}"; \
    zip="rclone-${ver}-linux-${arch}.zip"; \
    curl -fsSL -o "/tmp/${zip}" "https://downloads.rclone.org/${ver}/${zip}"; \
    curl -fsSL -o /tmp/SHA256SUMS "https://downloads.rclone.org/${ver}/SHA256SUMS"; \
    (cd /tmp && grep "${zip}" SHA256SUMS | sha256sum -c -); \
    unzip -j "/tmp/${zip}" "*/rclone" -d /usr/bin; \
    chmod 0755 /usr/bin/rclone; \
    rclone --version; \
    rm -f "/tmp/${zip}" /tmp/SHA256SUMS

# hdrprobe names a film's Dolby Vision profile and layer; dovi_tool, below, confirms a minimal layer.
# Each pin is a release tag and that file's SHA-256, in the layout renovate.json reads, so Renovate updates the two together.
# renovate: datasource=github-release-attachments depName=matthane/hdrprobe
ARG HDRPROBE_AMD64=v1.1.0:0545dcf044e55277de96e78a5fc3376567548cf21fae4c132635721f1f4cb065
# renovate: datasource=github-release-attachments depName=matthane/hdrprobe
ARG HDRPROBE_ARM64=v1.1.0:d1cf143ac5a695593f1e950ae48411510c4a3ab2bdc2d56525172b8b2228b293
RUN set -eux; \
    case "$(dpkg --print-architecture)" in \
        amd64) arch=x64; pin="${HDRPROBE_AMD64}" ;; \
        arm64) arch=arm64; pin="${HDRPROBE_ARM64}" ;; \
        *) echo "no hdrprobe build for this architecture" >&2; exit 1 ;; \
    esac; \
    tag="${pin%%:*}"; \
    name="hdrprobe-${tag#v}-linux-${arch}-static"; \
    curl -fsSL -o /tmp/hdrprobe.tar.gz "https://github.com/matthane/hdrprobe/releases/download/${tag}/${name}.tar.gz"; \
    echo "${pin#*:}  /tmp/hdrprobe.tar.gz" | sha256sum -c -; \
    mkdir -p /licenses/hdrprobe; \
    tar -xzf /tmp/hdrprobe.tar.gz -C /usr/bin --no-same-owner --strip-components=1 "${name}/hdrprobe"; \
    tar -xzf /tmp/hdrprobe.tar.gz -C /licenses/hdrprobe --no-same-owner --strip-components=1 \
        "${name}/LICENSE" "${name}/THIRD-PARTY-LICENSES.md"; \
    chmod 0755 /usr/bin/hdrprobe; \
    hdrprobe --version; \
    rm -f /tmp/hdrprobe.tar.gz

# renovate: datasource=github-release-attachments depName=quietvoid/dovi_tool
ARG DOVI_TOOL_AMD64=2.3.5:4b4aec111b84c2784a39468d5c23261a54c3acd33dd6a46bcc1572bc46318f87
# renovate: datasource=github-release-attachments depName=quietvoid/dovi_tool
ARG DOVI_TOOL_ARM64=2.3.5:92fa633f804045d0eba29c0fa6353b034c6920c22a52a13bf836d3b73146ecfc
RUN set -eux; \
    case "$(dpkg --print-architecture)" in \
        amd64) arch=x86_64; pin="${DOVI_TOOL_AMD64}" ;; \
        arm64) arch=aarch64; pin="${DOVI_TOOL_ARM64}" ;; \
        *) echo "no dovi_tool build for this architecture" >&2; exit 1 ;; \
    esac; \
    tag="${pin%%:*}"; \
    tgz="dovi_tool-${tag}-${arch}-unknown-linux-musl.tar.gz"; \
    curl -fsSL -o "/tmp/${tgz}" "https://github.com/quietvoid/dovi_tool/releases/download/${tag}/${tgz}"; \
    echo "${pin#*:}  /tmp/${tgz}" | sha256sum -c -; \
    tar -xzf "/tmp/${tgz}" -C /usr/bin --no-same-owner ./dovi_tool; \
    chmod 0755 /usr/bin/dovi_tool; \
    dovi_tool --version; \
    rm -f "/tmp/${tgz}"

# Copy full app source (including frontend)
COPY . .

# Rasterize holiday border SVGs to PNGs (cairosvg is a build-only dep).
# Runtime reads the PNGs directly, so the final image doesn't need cairo.
RUN pip3 install --no-cache-dir cairosvg && \
    python3 scripts/rasterize_borders.py && \
    pip3 uninstall -y cairosvg

# Frontend assets come from the native-platform `frontend` stage above — dist is
# just JS/CSS, so emulating the bundler for arm64 bought nothing and hung it.
COPY --from=frontend /app/frontend/dist ./frontend/dist

# -------------------------
# Stage 1b: builder + the :full image's Python deps
# -------------------------
# psd-tools (.psd export), Wand (ImageMagick bindings) and the cairosvg pin
# for SVG logo rendering — requirements-cl2k.txt is the one place they're
# pinned. Only the `full` runtime copies this stage's site-packages.
FROM builder AS builder-full
COPY requirements-cl2k.txt .
RUN pip3 install --no-cache-dir -r requirements-cl2k.txt

# -------------------------
# Stage 2: shared runtime base — everything except site-packages
# -------------------------
FROM ${PYTHON_IMAGE} AS runtime-base

# Referenced by the apt layer so a new day rebuilds it instead of reusing a cached upgrade.
ARG PACKAGES_DATE

WORKDIR /app

# Install minimal runtime dependencies. jdupes comes from Debian instead
# of being built from codeberg source — sidesteps recurring codeberg
# outages, and libjodycode is pulled in automatically as a dep.
RUN echo "packages as of ${PACKAGES_DATE}" && \
    apt-get update && \
    apt-get upgrade -y && \
    apt-get install -y --no-install-recommends curl git tzdata jdupes && \
    rm -rf /var/lib/apt/lists/*

# Both runtimes copy the builder's site-packages, its upgraded pip included; drop this
# stage's own pip so its older dist-info isn't left beside the builder's.
RUN python3 -m pip uninstall -y pip

# These tools were downloaded and checksum-verified in the builder stage.
COPY --from=builder /usr/bin/rclone /usr/bin/hdrprobe /usr/bin/dovi_tool /usr/bin/
COPY --from=builder /licenses/ /usr/share/doc/chub/licenses/
COPY deploy/docker/licenses/ /usr/share/doc/chub/licenses/

# Includes frontend/dist. --chown=0:0 states the ownership invariant the
# assertion below enforces.
COPY --from=builder --chown=0:0 /app .

# Frontend build output into /app/public, served read-only via STATIC_DIR.
RUN mkdir -p /app/public && \
    cp frontend/dist/index.html /app/public/index.html && \
    cp -r frontend/dist/assets /app/public/assets && \
    if [ -d frontend/dist/icons ]; then cp -r frontend/dist/icons /app/public/icons; fi && \
    if [ -d frontend/dist/img ]; then cp -r frontend/dist/img /app/public/img; fi && \
    if [ -d frontend/dist/posters ]; then cp -r frontend/dist/posters /app/public/posters; fi

# Bytecode baked here; PYTHONDONTWRITEBYTECODE keeps /app read-only at runtime.
RUN python3 -m compileall -q /app/backend /app/main.py

# start.sh remaps this user to PUID/PGID at runtime; -o is required on both
# because gid 100 is already `users` in the base image.
RUN set -e; \
    groupadd -o -g 100 dockeruser; \
    useradd -o -u 99 -g 100 dockeruser; \
    unreadable="$(find /app \( -type f ! -perm -0004 \) -o \( -type d ! -perm -0005 \) | head -20)"; \
    if [ -n "$unreadable" ]; then echo "not world-readable:"; echo "$unreadable"; exit 1; fi; \
    writable="$(find /app -xdev \( -perm /022 -o ! -user root \) -print -quit)"; \
    if [ -n "$writable" ]; then echo "writable by non-root below /app:"; echo "$writable"; exit 1; fi

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=5 \
  CMD curl -f http://localhost:8000/api/health || exit 1

VOLUME /config

# Metadata and labels
LABEL description="CHUB — Chodeus' Media Script Hub" \
      org.opencontainers.image.source="https://github.com/chodeus/chub" \
      org.opencontainers.image.title="chub" \
      org.opencontainers.image.description="CHUB — Chodeus' Media Script Hub. Self-hosted media asset manager for Plex/ARR." \
      org.opencontainers.image.licenses="MIT"

# Branch and build number arguments
ARG BRANCH="master"
ARG BUILD_NUMBER=""
ENV BRANCH=${BRANCH}
ENV BUILD_NUMBER=${BUILD_NUMBER}
ENV CONFIG_DIR=/config
ENV LOG_DIR=/config/logs
ENV STATIC_DIR=/app/public
ENV TZ=America/Los_Angeles
ENV PORT=8000
ENV HOST=0.0.0.0
ENV DOCKER_ENV=true
# Flush stdout/stderr per write so container logs stay chronologically
# ordered — without this, print() block-buffers to the pipe and interleaves
# out of order with the per-record-flushed logging handlers.
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
# platformdirs-based libraries otherwise write app state to a home dir that is
# not on a volume; keep it in /config alongside everything else.
ENV XDG_CONFIG_HOME=/config/.config
ENV XDG_CACHE_HOME=/config/.cache
ENV XDG_DATA_HOME=/config/.local/share

ENTRYPOINT ["bash", "scripts/start.sh"]

# -------------------------
# Stage 3: :full — the lean runtime plus the CL2K toolchain
# -------------------------
FROM runtime-base AS full

# imagemagick (Wand), librsvg2-2 (SVG logos), fonts-dejavu-core (fallback font), cabextract
# (install_fonts.sh). Not ttf-mscorefonts-installer: it fetches from flaky SourceForge mirrors.
RUN set -eux; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        imagemagick librsvg2-2 fonts-dejavu-core \
        fontconfig cabextract; \
    rm -rf /var/lib/apt/lists/*

# The EULA permits redistributing the unmodified installer, not extracted .ttf files, so the
# image ships the .exe + EULA and scripts/install_fonts.sh unpacks Arial into /config per host.
COPY deploy/docker/fonts/arial32.exe deploy/docker/fonts/LICENSE-mscorefonts.txt /usr/share/chub/fonts/

# Python deps from the full builder — the only place cl2k wheels exist.
# Must match PYTHON_IMAGE's Python version (renovate.json holds Python bumps for approval)
COPY --from=builder-full /usr/local/lib/python3.14/site-packages /usr/local/lib/python3.14/site-packages
COPY --from=builder-full /usr/local/bin /usr/local/bin

# Turns every extension's functional hooks on (backend/extensions/__init__.py).
ENV CHUB_IMAGE_FLAVOR=full

# -------------------------
# Stage 4: :latest — lean runtime. LAST so a bare `docker build` builds it.
# -------------------------
FROM runtime-base AS runtime

# Python deps from the lean builder: no cl2k wheels anywhere in this image.
# Must match PYTHON_IMAGE's Python version (renovate.json holds Python bumps for approval)
COPY --from=builder /usr/local/lib/python3.14/site-packages /usr/local/lib/python3.14/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Extensions' functional hooks off; config/tables stay registered so a config
# written under :full keeps loading and round-tripping here.
ENV CHUB_IMAGE_FLAVOR=lean

# The tag this build is published under; the update check compares with it (backend/util/version.py).
ARG ROLLING_TAG="latest"
ENV CHUB_ROLLING_TAG=${ROLLING_TAG}
