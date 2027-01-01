# syntax=docker/dockerfile:1
FROM python:3.15-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS python
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1

FROM python AS deps
WORKDIR /build
COPY build.lock requirements.lock ./
# Only atomicwrites is distributed as a source archive. Build it with pinned tools.
RUN python -m pip install --require-hashes --only-binary=:all: -r build.lock \
 && python -m pip wheel --no-build-isolation --require-hashes --only-binary=:all: \
      --no-binary=atomicwrites --wheel-dir=/wheels -r requirements.lock \
 && python -m venv --without-pip /opt/venv \
 && python -m pip --python /opt/venv install --no-index --no-deps --ignore-installed /wheels/*.whl \
 && python -m pip --python /opt/venv check

FROM python AS app
WORKDIR /app
COPY --from=deps /opt/venv /opt/venv
COPY LICENSE ./
COPY meshbridge/ ./meshbridge/
ENV HOME=/tmp TMPDIR=/tmp
USER 991:991
ENTRYPOINT ["/opt/venv/bin/python", "-EBu", "-m", "meshbridge"]
CMD ["run"]

# CI only: the published image never contains this layer or the test server.
FROM app AS verify
USER 0:0
COPY quality.lock pyproject.toml ./
RUN python -m pip install --require-hashes --only-binary=:all: -r quality.lock \
 && python -m venv /opt/lab \
 && /opt/lab/bin/python -m pip install matrix-synapse==1.167.1
COPY tests/ ./tests/
ENV SYNAPSE_PYTHON=/opt/lab/bin/python RUFF_NO_CACHE=true
USER 991:991
ENTRYPOINT ["/bin/sh", "-ec"]
CMD ["ruff check --no-cache . && ruff format --check --no-cache . && /opt/venv/bin/python -EBu -m unittest discover -s tests && /opt/venv/bin/python -EBu -m tests.integration"]

FROM app AS release
ARG SOURCE=https://github.com/AdriSchmi/meshcore-matrix-bridge
ARG REVISION=local
ARG VERSION=dev
LABEL org.opencontainers.image.title="MeshCore Matrix Bridge" \
      org.opencontainers.image.description="Encrypted Matrix rooms for a MeshCore Companion over TCP" \
      org.opencontainers.image.source=$SOURCE \
      org.opencontainers.image.revision=$REVISION \
      org.opencontainers.image.version=$VERSION \
      org.opencontainers.image.licenses="MIT"
HEALTHCHECK --interval=25s --timeout=8s --start-period=120s --retries=4 \
  CMD ["/opt/venv/bin/python", "-EB", "-m", "meshbridge", "health"]
