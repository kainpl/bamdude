# Build frontend
FROM node:22-bookworm-slim AS frontend-builder

WORKDIR /app/frontend

# Copy package files first for better caching
COPY frontend/package*.json ./

# Use cache mount for npm
RUN --mount=type=cache,target=/root/.npm \
    npm ci

COPY frontend/ ./
RUN npm run build

# Generate client packages at build time; the farm never installs Node/npm for MCP.
FROM node:22-bookworm-slim AS ai-package-builder
WORKDIR /app
COPY integrations/mcp-adapter/package*.json ./integrations/mcp-adapter/
RUN --mount=type=cache,target=/root/.npm npm --prefix integrations/mcp-adapter ci --ignore-scripts
COPY integrations/ ./integrations/
COPY LICENSE ./LICENSE
COPY backend/app/core/config.py ./backend/app/core/config.py
RUN npm --prefix integrations/mcp-adapter run build

# Production image — Debian Trixie picks up ffmpeg 5→7 and OpenSSL 3.0→3.3.
# Frontend-builder above stays on Bookworm until Node.js publishes Trixie variants.
FROM python:3.12-slim-trixie

WORKDIR /app

# Install system dependencies. libgl1, libx11-6 and libexpat1 are what the
# STEP-preview CAD component's native closure needs from the system (measured on
# a clean trixie: libGL.so.1, libX11.so.6, libexpat.so.1). ffmpeg pulls them in
# today; they are named so that a slimmer ffmpeg can never drop them silently.
# libatomic1 is named for the same reason: the pinned Node.js below needs it.
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
    curl \
    ffmpeg \
    gnupg \
    gosu \
    iproute2 \
    libatomic1 \
    libcap2-bin \
    libexpat1 \
    libgl1 \
    libx11-6 \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install the Tailscale package for its CLI; it also ships tailscaled, which
# BamDude does not launch — the daemon used here runs on the host.
# `services/virtual_printer/tailscale.py` shells out to `tailscale status --json`
# via the host's socket, which the user mounts in through docker-compose when
# they want the tailnet IP / MagicDNS name on the VP card. Without the binary
# the feature can never report anything in Docker (shutil.which returns None →
# available=False), no matter how the socket is mounted. Without the socket
# mount the binary is harmless — the code logs a one-time hint and the card just
# shows Tailscale as unavailable.
RUN curl -fsSL https://pkgs.tailscale.com/stable/debian/trixie.noarmor.gpg \
        -o /usr/share/keyrings/tailscale-archive-keyring.gpg \
    && curl -fsSL https://pkgs.tailscale.com/stable/debian/trixie.tailscale-keyring.list \
        -o /etc/apt/sources.list.d/tailscale.list \
    && apt-get update && apt-get install -y --no-install-recommends tailscale \
    && rm -rf /var/lib/apt/lists/*

# Allow binding to privileged ports (e.g. 990/FTPS) as non-root user.
# File capabilities are more reliable than Docker cap_add with user: directive,
# which depends on ambient capability support in the container runtime.
RUN setcap cap_net_bind_service=+ep "$(readlink -f /usr/local/bin/python3)"

# Install Python dependencies with cache mount. The runtime container is
# updated by replacing the image; pip itself is build-only, so remove it from
# this same layer after installation. Its vendored Python packages otherwise
# remain in the final image even after the app's copies have been patched.
# pip is upgraded to >=26.1 first to close CVE-2026-6357 — the python:3.12-slim
# base image ships pip 25.0.1, which runs its self-update check after installing
# wheels, so a hostile wheel could hijack stdlib imports during install. Upgrade
# happens immediately before the requirements.lock install so the requirements
# install runs under the patched pip and the dist-info in the final image is the
# fixed version. Floor is enforced at the image-build layer where the vulnerable
# copy actually lived — no requirements change needed. requirements.lock pins the
# exact versions that were tested (CONTRIBUTING.md); requirements.txt, their
# bounds, is what it is compiled from.
#
# The STEP-preview CAD component (spec §8) is installed in this same layer,
# because its installer is pip: the helper and its catalog are copied first, on
# their own, and the bundle lands in /app/runtime/step-preview — never DATA_DIR,
# never written at runtime. Exit 3 (no build for this architecture, e.g. armv7)
# leaves an image without STEP pictures; any other failure fails the build. A
# candidate pin is installed only with STEP_PREVIEW_CANDIDATE=1 (development);
# a release image needs a release pin. This early layer has no backend yet, so
# it can only check the import (--import-only, named so in its answer): the
# image's acceptance is the full verify below — a real STEP->PNG.
ARG STEP_PREVIEW_CANDIDATE=0
COPY requirements.txt requirements.lock ./
COPY backend/__init__.py ./backend/
COPY backend/app/__init__.py backend/app/step_runtime.py backend/app/step_preview_probe.py ./backend/app/
COPY backend/app/services/__init__.py backend/app/services/step_runtime_child.py \
     backend/app/services/part_render_tree.py backend/app/services/worker_containment.py \
     backend/app/services/worker_env.py ./backend/app/services/
COPY backend/app/data/step_runtime_manifest.json backend/app/data/step_runtime_closure.json ./backend/app/data/
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --root-user-action=ignore --upgrade 'pip>=26.2' \
 && pip install --root-user-action=ignore -r requirements.lock \
 && { python -m backend.app.step_runtime install --app-dir /app --import-only \
        $( [ "$STEP_PREVIEW_CANDIDATE" = 1 ] && echo --allow-candidate ) || [ "$?" -eq 3 ]; } \
 && pip uninstall --yes pip

# Part-render runtime (spec §6): the pinned official Node.js for this
# architecture, verified against render_runtime.json. Provisioned from a copy of
# the module and the manifest alone, after the Python dependencies: the layer is
# rebuilt only when render_runtime.py or the pin changes. The official build
# needs glibc and libstdc++, which the base image has, and libatomic (above);
# without one of them the provisioning fails this build.
COPY backend/app/services/render_runtime.py /opt/render-runtime/render_runtime.py
COPY backend/app/data/render_runtime.json /opt/render-runtime/render_runtime.json
RUN python /opt/render-runtime/render_runtime.py provision --runtime /app/runtime --manifest /opt/render-runtime/render_runtime.json \
    && rm -rf /opt/render-runtime

# Copy backend
COPY backend/ ./backend/
COPY integrations/agent-skills/ ./integrations/agent-skills/
COPY --from=ai-package-builder /app/integrations/ai-plugins/dist/ ./integrations/ai-plugins/dist/

# The CAD bundle against the backend it serves, the image's acceptance: a full
# read-only verify (receipt, rehash, import, and the probe STEP converted and
# rendered to a PNG) with pip already gone. 3 = no build for this architecture.
RUN python -m backend.app.step_runtime verify --app-dir /app || [ "$?" -eq 3 ]

# Copy built frontend from builder stage
COPY --from=frontend-builder /app/static ./static

# BamDude's licence and this image's third-party notices: every Python package
# installed above, the web interface's npm packages (Vite writes their licences
# beside the bundle), the Debian packages, and what licensing/components.json
# names (scripts/third_party_notices.py). The generator and its texts are
# mounted, not copied, so they leave no layer behind. A Python package without
# a licence text fails the build here.
COPY LICENSE ./LICENSE
RUN --mount=type=bind,source=scripts/third_party_notices.py,target=/tmp/notices/third_party_notices.py \
    --mount=type=bind,source=licensing,target=/tmp/notices/licensing \
    python /tmp/notices/third_party_notices.py --platform docker --payload-root / \
        --site-packages "$(python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')" \
        --frontend-licences /app/static/third-party-licenses.md \
        --licensing /tmp/notices/licensing \
        --node-manifest /app/backend/app/data/render_runtime.json \
        --config-py /app/backend/app/core/config.py \
        --dpkg --out /app/THIRD_PARTY_NOTICES.txt

# Create data directories. Ownership is normalised at startup by the
# entrypoint (chowns to PUID:PGID and drops privileges via gosu before
# exec'ing the app), so we don't need a chmod 777 hack here — that was
# the workaround for the previous compose `user: "1000:1000"` model and
# only worked when the volume's perms happened to survive (named volume
# first-create case; bind-mount-source case bit users in upstream #1211 / #668).
#
# The sentinel file is needed so a freshly-created Docker named volume
# isn't "empty" from Docker's POV. On empty volumes Docker resyncs the
# directory metadata (incl. ownership) from the image on every mount,
# which would mean our entrypoint chown gets reverted on every restart
# and re-fired on every start (slow on multi-GB archive dirs). With a
# sentinel inside the volume on first mount, Docker considers the
# volume populated and stops resyncing, so the chown is genuinely
# one-shot.
RUN mkdir -p /app/data /app/logs && \
    : >/app/data/.bamdude && \
    : >/app/logs/.bamdude

# Entrypoint script: handles PUID/PGID + ownership normalisation +
# privilege drop. See deploy/docker-entrypoint.sh for the full rationale.
COPY deploy/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# OCI labels — auto-link GHCR package to repo
LABEL org.opencontainers.image.source="https://github.com/kainpl/bamdude"
LABEL org.opencontainers.image.description="BamDude — 3D printer management for Bambu Lab"

# Environment variables
ENV PYTHONUNBUFFERED=1
ENV DATA_DIR=/app/data
ENV LOG_DIR=/app/logs
ENV PORT=8000
# glibc gives each thread that allocates its own 64 MB arena (up to 8 per CPU)
# and rarely returns freed memory from them, so a long-running server grew by
# tens of MiB a day (upstream Bambuddy #3834). Two arenas keep it flat.
ENV MALLOC_ARENA_MAX=2
# Pin matplotlib's cache (used lazily by the STL thumbnail generator) to a
# uid-agnostic writable dir. HOME=/app is root-owned and not writable by the
# PUID:PGID the entrypoint drops to, so matplotlib logged "Permission denied"
# and re-scanned fonts into a wiped /tmp/matplotlib-* on every STL upload
# (upstream Bambuddy #1318 / commit 8e241915).
ENV MPLCONFIGDIR=/tmp/matplotlib

EXPOSE 322
EXPOSE 990
EXPOSE 3000
EXPOSE 3002
EXPOSE 6000
EXPOSE 8000
EXPOSE 8883
EXPOSE 50000-50100

# Health check (uses PORT env var via shell)
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request, os; urllib.request.urlopen(f'http://localhost:{os.environ.get(\"PORT\", \"8000\")}/health')" || exit 1

# Run the application
# Use standard asyncio loop (uvloop has permission issues in some Docker environments)
# Port is configurable via PORT environment variable (default: 8000)
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
# HOST lets an operator bind loopback-only (HOST=127.0.0.1) when a reverse
# proxy on the same host fronts the app; the default is unchanged. The native
# installers already expose this as BIND_ADDRESS.
# --loop asyncio is NOT optional here — uvloop's TLS layer silently truncates
# 3MFs uploaded to the virtual printer on a ragged EOF (#1896).
# Replace the expansion shell: container SIGTERM must reach uvicorn/lifespan,
# not leave it waiting behind PID 1 while Docker kills the NATS child tree.
CMD ["sh", "-c", "exec uvicorn backend.app.main:app --host ${HOST:-0.0.0.0} --port ${PORT:-8000} --loop asyncio --timeout-graceful-shutdown 15"]
