# syntax=docker/dockerfile:1.7
# remotebackups: scheduled rsync backups of home-server folders to another host.
# Three stages: resolve the locked Python environment with uv, assemble the runtime filesystem,
# then ship that filesystem as the only layer of an otherwise empty image.

# Tag and digest: a tag can be pushed again with other contents, a digest cannot. Both images
# are stages so that Dependabot, which reads FROM lines, keeps tag and digest current.
# uv from Docker Hub, not ghcr.io: same image, but Dependabot's cooldown needs a publication
# date and only finds one there
FROM astral/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv
FROM python:3.13.18-alpine3.25@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e AS base

FROM base AS builder
COPY --from=uv /uv /bin/uv
# UV_NO_BUILD: a dependency without a musl wheel fails the build here instead of compiling quietly
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_BUILD=1 UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /build
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-default-groups --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-default-groups --no-editable

FROM base AS rootfs
# apk upgrade: the base is pinned, so Alpine's fixes for its packages arrive here, at each build.
# Nothing imports sqlite: .python-rundeps is redeclared without it so apk lets it go, and an
# empty list stops the build. apk info without --no-cache leaves the package index in the image.
# The rest never runs here: pip, whose vendored urllib3, msgpack and setuptools are what image
# scanners flag, ensurepip, idle, pydoc, the C headers and CPython's own test modules
RUN apk upgrade --no-cache \
    && apk add --no-cache rsync openssh-client sshpass tini tzdata ca-certificates \
    && rundeps="$(apk info --no-cache -R .python-rundeps | sed 1d | grep -v -e '^$' -e '^so:libsqlite3\.')" \
    && apk add --no-cache --virtual .python-rundeps $rundeps \
    && apk del --no-cache sqlite-libs \
    && rm -rf /usr/local/include /usr/local/bin/pip* /usr/local/bin/idle* /usr/local/bin/pydoc* \
              /usr/local/bin/*-config \
    && cd /usr/local/lib/python3.* \
    && rm -rf site-packages/pip* ensurepip idlelib sqlite3 lib-dynload/_sqlite3.* \
              lib-dynload/_test* lib-dynload/_ctypes_test.* lib-dynload/_xxtestfuzz.* lib-dynload/xx*
COPY --from=builder /opt/venv /opt/venv

# An empty image with that filesystem as its one layer: on top of the base image's layers, what
# the stage above deleted or upgraded would still be shipped underneath, hidden but downloaded
FROM scratch
COPY --from=rootfs / /
# scratch inherits nothing: PATH and LANG are the base image's, restated
ENV PATH=/opt/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CONFIG_DIR=/config \
    TZ=Etc/UTC
# No VOLUME for /config: Docker would back a forgotten mount with an anonymous volume, which
# looks like a mount to the startup warning meant to catch exactly that
EXPOSE 8080
# busybox wget, not `remotebackups healthcheck`: starting Python and importing the application
# for every check costs far more than the check. -Y off: a proxy variable must not capture it.
# WEB_HOST's "every address" is asked on loopback; an IPv6 address needs brackets in the URL
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD h="${WEB_HOST:-0.0.0.0}"; case "$h" in 0.0.0.0) h=127.0.0.1 ;; ::) h=::1 ;; esac; \
        case "$h" in *:*) h="[$h]" ;; esac; \
        wget -q -Y off -T 4 -O /dev/null "http://$h:${WEB_PORT:-8080}/healthz"
ENTRYPOINT ["/sbin/tini", "--", "remotebackups"]
CMD ["run"]
