# Keep the Loki release and runtime config while updating its Go standard library.
FROM --platform=$BUILDPLATFORM golang:1.26.12@sha256:805f66418d40714e1e2d270cf9f67d6e5e058bb059f0a39d3e51e924b27e33a8 AS build

WORKDIR /src
ADD --checksum=sha256:f4aba5fa2867d60e77f08b0d9e7d65bfae79502bb85c8b56aa22206b2d3cc3d8 https://codeload.github.com/grafana/loki/tar.gz/refs/tags/v3.7.11 /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 && rm /tmp/source.tar.gz

ARG TARGETARCH
ARG TARGETOS
ENV GOTOOLCHAIN=local
RUN --network=none --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -mod=vendor -buildvcs=false -trimpath -tags=netgo \
        -ldflags="-s -w -X github.com/grafana/loki/v3/pkg/util/build.Version=3.7.11 -X github.com/grafana/loki/v3/pkg/util/build.Revision=56f8c86a518e652c21f4d13db10e193b729115d8 -X github.com/grafana/loki/v3/pkg/util/build.Branch=release-3.7.x" \
        -o /out/loki ./cmd/loki

FROM docker.io/grafana/loki:3.7.11@sha256:4c86f2ad5003304c8da84d29da2279b04eb999d716f8089c88e4fa4a44b0781e AS loki-runtime
COPY --from=build /out/loki /usr/bin/loki
USER 10001
