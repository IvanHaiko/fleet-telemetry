# Release image of the Python services (ADR-0062): the recording worker's
# runtime plus pymavlink, with one commit's source baked in at /workspace.
# Built only by scripts/release.py from `git archive` of a clean commit, so
# nothing outside that commit (private runs, credentials) can enter it.
# The base and the worker wheels are those of runtime/recording/Dockerfile.
FROM python:3.13.18-slim-trixie@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/workspace \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY runtime/recording/worker-requirements.txt runtime/release/mavlink-requirements.txt /opt/release/
# Every wheel is hash-pinned; no dependency resolution or source build is allowed.
RUN pip install --no-deps --only-binary=:all: --require-hashes \
        -r /opt/release/worker-requirements.txt \
        -r /opt/release/mavlink-requirements.txt

# A fresh named evidence volume inherits this owner on first mount.
RUN mkdir /evidence && chown 10001:10001 /evidence

# Root-owned and read-only for the service user, like the local bind mount.
COPY . /workspace

ARG REVISION
LABEL org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.source="https://github.com/IvanHaiko/fleet-telemetry"
ENV FLEET_RELEASE="${REVISION}"

USER 10001:10001
WORKDIR /workspace
# -P keeps the working directory off sys.path; PYTHONPATH names the source.
ENTRYPOINT ["python", "-P", "-m"]
