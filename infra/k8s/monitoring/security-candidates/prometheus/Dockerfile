# Preserve the v3.16.0 UI, configuration and distroless runtime while rebuilding both binaries.
FROM --platform=$BUILDPLATFORM golang:1.27.5@sha256:3e9fdd830830e9c6005d172aefd8a14aa1fd193c9975c6cb244b7810173f6d1a AS build

WORKDIR /src
ADD --checksum=sha256:5691de55569c79ac40b5ddef0336cfd13f8b50ae85e541f401af16be45b9a270 https://codeload.github.com/prometheus/prometheus/tar.gz/e2e28adeee2c5883d000fc82aca6008cfbf7e96d /tmp/source.tar.gz
ADD --checksum=sha256:000a45231f6dd22a5703218aad3ee11da125c8a44d1824a27670416c07531001 https://github.com/prometheus/prometheus/releases/download/v3.16.0/prometheus-web-ui-3.16.0.tar.gz /tmp/ui.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 \
    && mkdir /ui && tar -xzf /tmp/ui.tar.gz -C /ui \
    && PREBUILT_ASSETS_STATIC_DIR=/ui/static bash scripts/compress_assets.sh \
    && rm /tmp/source.tar.gz /tmp/ui.tar.gz

ENV GOTOOLCHAIN=local GODEBUG=http2client=0
RUN --mount=type=cache,target=/go/pkg/mod \
    go get golang.org/x/net@v0.64.0 github.com/klauspost/compress@v1.20.2 && go mod verify

ARG TARGETARCH
ARG TARGETOS
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -mod=readonly -trimpath \
      -tags=netgo,builtinassets -ldflags="-s -w -X github.com/prometheus/common/version.Version=3.16.0 -X github.com/prometheus/common/version.Revision=e2e28adeee2c5883d000fc82aca6008cfbf7e96d" \
      -o /out/ ./cmd/prometheus ./cmd/promtool

FROM quay.io/prometheus/prometheus:v3.16.0-distroless@sha256:9764044e09eb2c9e1abdb12d0f0188d4efb7384b0262d3c080f0fc59045c89ba
COPY --from=build /out/prometheus /out/promtool /usr/bin/
USER 65532
