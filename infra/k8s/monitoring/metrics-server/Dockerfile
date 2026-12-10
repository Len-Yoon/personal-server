# Rebuild the bundled metrics-server while retaining its runtime image and entrypoint.
FROM --platform=$BUILDPLATFORM golang:1.26.11@sha256:dd1390438221f8eeb6ac8d2c298a22a55a7212a09d2e66bee100f6103e036d62 AS build

WORKDIR /src
ADD --checksum=sha256:dfac268a380337c386b73e24e00f08309b6617a56dc4f92833702e166ca79820 https://codeload.github.com/kubernetes-sigs/metrics-server/tar.gz/550205bb75d8997b3d61d55f3972c302cede0545 /tmp/metrics-server.tar.gz
RUN tar -xzf /tmp/metrics-server.tar.gz --strip-components=1 && rm /tmp/metrics-server.tar.gz

# Keep module downloads compatible with the Mac build network. The runtime stage inherits neither setting.
ENV GOTOOLCHAIN=local GODEBUG=http2client=0
# x/net also selects the fixed x/crypto and x/text versions through its go.mod.
RUN --mount=type=cache,target=/go/pkg/mod \
    go get golang.org/x/net@v0.62.0 google.golang.org/grpc@v1.83.2 \
      github.com/google/cel-go@v0.29.0 go.opentelemetry.io/otel/trace@v1.47.0 \
      go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracegrpc@v1.47.0 \
    && go mod tidy && go mod verify

ARG TARGETARCH
ARG TARGETOS
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    make metrics-server OS="$TARGETOS" ARCH="$TARGETARCH" \
      GIT_TAG=v0.9.1 GIT_COMMIT=550205bb75d8997b3d61d55f3972c302cede0545 \
      BUILD_DATE="$(date -u -d "@$(stat -c %Y Makefile)" +'%Y-%m-%dT%H:%M:%SZ')"

FROM rancher/mirrored-metrics-server:v0.9.1@sha256:9b0ba1926e1d3089673f45461c3c1416109dea33b3ba3434048defd380df329b
COPY --from=build --chmod=0755 /src/metrics-server /metrics-server
USER 65534
