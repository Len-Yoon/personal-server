# Rebuild the exact CoreDNS v1.15.0 source against fixed HTTP/2 and tracing dependencies.
FROM --platform=$BUILDPLATFORM golang:1.27.4@sha256:6c84d962396dfb090cedb41e7ec9e9f979888641bb159a317a2bcb11c4f99bd5 AS build

WORKDIR /src
ADD --checksum=sha256:94c2c332ce7cdd724da9caead82e145b322e0d0590f77984c252dd659bf335c0 https://codeload.github.com/coredns/coredns/tar.gz/a6fde3fe339c6ec848447e11cc9796be8c97b4e0 /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 && rm /tmp/source.tar.gz

ENV GOTOOLCHAIN=local GODEBUG=http2client=0
RUN --mount=type=cache,target=/go/pkg/mod \
    go get golang.org/x/net@v0.62.0 go.opentelemetry.io/otel/trace@v1.47.0 \
    && go mod tidy && go mod verify

ARG TARGETARCH
ARG TARGETOS
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -mod=readonly -trimpath \
      -tags=grpcnotrace -ldflags="-s -w -X github.com/coredns/coredns/coremain.GitCommit=a6fde3f" \
      -o /out/coredns .

# Restore the low-port capability set by the upstream CoreDNS Dockerfile.
RUN apt-get update && apt-get install -y --no-install-recommends libcap2-bin \
    && setcap cap_net_bind_service=+ep /out/coredns \
    && rm -rf /var/lib/apt/lists/*

FROM rancher/mirrored-coredns-coredns:1.15.0@sha256:0a9d8c8ddf34347eb59aad9a8784f0710de88d6d112726d11d271f9bc6daca26
COPY --from=build /out/coredns /coredns
USER 65532:65532
