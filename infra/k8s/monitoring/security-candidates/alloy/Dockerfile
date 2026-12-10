# Backport the exact OTel security fix without changing Alloy's HTTP config API.
FROM --platform=$BUILDPLATFORM golang:1.27.4@sha256:6c84d962396dfb090cedb41e7ec9e9f979888641bb159a317a2bcb11c4f99bd5 AS toolchain
FROM --platform=$BUILDPLATFORM grafana/alloy-build-image:v0.1.37@sha256:716ebb596222e7d046384e7bcc908ad8db8e1eaf5efb89bef3183d8c9fdf6c54 AS build

COPY --from=toolchain /usr/local/go /opt/alloy-go
ENV PATH=/opt/alloy-go/bin:${PATH} GOTOOLCHAIN=local GODEBUG=http2client=0
WORKDIR /src/alloy
ADD --checksum=sha256:fd80bbeb2833220792658038dbc4693ffec70ba98c4cdc0565fb4b177c3cc463 https://codeload.github.com/grafana/alloy/tar.gz/3e1d273630813f778e360861019193863ab91b2e /tmp/alloy.tar.gz
RUN tar -xzf /tmp/alloy.tar.gz --strip-components=1 && rm /tmp/alloy.tar.gz

RUN --mount=type=cache,target=/root/.npm npm --prefix internal/web/ui ci --no-audit --no-fund \
    && npm --prefix internal/web/ui run build

ADD --checksum=sha256:827bbd62d29ee8d51ad54fd31f4be8bbddf12b40c543fa1e2c1328a1db860d0f https://github.com/open-telemetry/opentelemetry-collector/commit/2583302d78e19c4cf7fda45b664ea55cdf39a735.patch /tmp/otel-fix.patch

# v1.71.0 removed fields Alloy still uses. Preserve those settings and backport
# only the three production files changed by GHSA-vf52-ppm4-c35w.
RUN --mount=type=cache,target=/go/pkg/mod \
    go mod download go.opentelemetry.io/collector/config/configgrpc@v1.70.0 \
        go.opentelemetry.io/collector/config/confighttp@v0.164.0 \
    && mkdir -p /src/otel-backport/config \
    && cp -R /go/pkg/mod/go.opentelemetry.io/collector/config/configgrpc@v1.70.0 /src/otel-backport/config/configgrpc \
    && cp -R /go/pkg/mod/go.opentelemetry.io/collector/config/confighttp@v0.164.0 /src/otel-backport/config/confighttp \
    && chmod -R u+w /src/otel-backport \
    && (cd /src/otel-backport && git apply \
        --include='config/configgrpc/configgrpc.go' \
        --include='config/configgrpc/internal/grpccompression/zstd/zstd.go' \
        --include='config/confighttp/compression.go' /tmp/otel-fix.patch) \
    && rm /tmp/otel-fix.patch \
    && go mod edit \
        -replace=go.opentelemetry.io/collector/config/configgrpc=../otel-backport/config/configgrpc \
        -replace=go.opentelemetry.io/collector/config/confighttp=../otel-backport/config/confighttp \
    && go -C collector mod edit \
        -replace=go.opentelemetry.io/collector/config/configgrpc=../../otel-backport/config/configgrpc \
        -replace=go.opentelemetry.io/collector/config/confighttp=../../otel-backport/config/confighttp

ARG TARGETOS
ARG TARGETARCH
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    GOFLAGS="-trimpath -p=4" make alloy GOOS="$TARGETOS" GOARCH="$TARGETARCH" GOARM= \
        VERSION=v1.22.0 GIT_BRANCH=HEAD GIT_REVISION=3e1d273 \
        BUILDER_USER=alloy BUILDER_HOST=build SOURCE_DATE_EPOCH=1794540461 \
        RELEASE_BUILD=1 SKIP_CODE_GENERATION=1 SKIP_UI_BUILD=1 \
        GO_TAGS="netgo embedalloyui promtail_journal_enabled" \
    && go -C collector mod verify \
    && go version -m build/alloy > /tmp/alloy-modules \
    && grep -F '../../otel-backport/config/configgrpc' /tmp/alloy-modules \
    && grep -F '../../otel-backport/config/confighttp' /tmp/alloy-modules

FROM docker.io/grafana/alloy:v1.22.0@sha256:9acc2529bc1edb7f5b2bd801dd8334ebc80c158e3a9e5526ecd7c9a273d43189 AS alloy-runtime
COPY --from=build --chown=473:473 /src/alloy/build/alloy /usr/bin/alloy

FROM scratch AS alloy-security-mirror

FROM alloy-runtime
USER root
# Apply the Ubuntu 24.04 security fixes as a group for each source package.
ARG ALLOY_SECURITY_APT_URL=http://security.ubuntu.com/ubuntu
RUN --mount=from=alloy-security-mirror,target=/mnt/ubuntu-security \
    set -eu; \
    printf 'deb [by-hash=no signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s noble-security main\n' "$ALLOY_SECURITY_APT_URL" \
        > /tmp/alloy-security.list; \
    apt-get -o Dir::Etc::sourcelist=/tmp/alloy-security.list -o Dir::Etc::sourceparts=- update; \
    apt-get -o Dir::Etc::sourcelist=/tmp/alloy-security.list -o Dir::Etc::sourceparts=- \
        install -y --no-install-recommends --only-upgrade \
        libc-bin libc6 \
        bsdutils libblkid1 libmount1 libsmartcols1 libuuid1 mount util-linux \
        libssl3t64 openssl libzstd1 tar; \
    rm /tmp/alloy-security.list; \
    rm -rf /var/lib/apt/lists/*; \
    for requirement in \
        libc-bin=2.39-0ubuntu8.13 libc6=2.39-0ubuntu8.13 \
        bsdutils=1:2.39.3-9ubuntu6.7 libblkid1=2.39.3-9ubuntu6.7 \
        libmount1=2.39.3-9ubuntu6.7 libsmartcols1=2.39.3-9ubuntu6.7 \
        libuuid1=2.39.3-9ubuntu6.7 mount=2.39.3-9ubuntu6.7 \
        util-linux=2.39.3-9ubuntu6.7 libssl3t64=3.0.13-0ubuntu3.18 \
        openssl=3.0.13-0ubuntu3.18 libzstd1=1.5.5+dfsg2-2ubuntu0.1 \
        tar=1.35+dfsg-3ubuntu0.5; do \
        installed="$(dpkg-query -W -f='${Version}' "${requirement%%=*}")"; \
        dpkg --compare-versions "$installed" ge "${requirement#*=}"; \
    done
# Use the packaged Alloy account by default. The Loki lab pod still supplies
# its own UID/GID and writable storage mount for the read-only container.
USER 473:473
