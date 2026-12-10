FROM --platform=$BUILDPLATFORM golang:1.26.11@sha256:dd1390438221f8eeb6ac8d2c298a22a55a7212a09d2e66bee100f6103e036d62 AS build

WORKDIR /src
ADD --checksum=sha256:fffdaa8e6bbb0e2e9b2d07886bd70ef2f4b6507901ffb0de678b5486b6a46eba https://codeload.github.com/kubernetes/kube-state-metrics/tar.gz/4ffeda2ef866b0fef372849825a803296483b336 /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 && rm /tmp/source.tar.gz

# The build-only transport setting does not change the runtime's HTTP clients.
ENV GOTOOLCHAIN=local GODEBUG=http2client=0
RUN --mount=type=cache,target=/go/pkg/mod \
    go get golang.org/x/net@v0.62.0 google.golang.org/grpc@v1.83.2 \
      github.com/google/cel-go@v0.29.0 go.opentelemetry.io/otel/trace@v1.47.0 \
      go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracegrpc@v1.47.0 \
    && go mod tidy && go mod verify

ARG TARGETOS
ARG TARGETARCH
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    client_go_version="$(go list -mod=readonly -m -f '{{.Version}}' k8s.io/client-go)" \
    && CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" \
       go build -trimpath -mod=readonly \
         -ldflags="-s -w \
           -X github.com/prometheus/common/version.Version=v2.20.0 \
           -X github.com/prometheus/common/version.Revision=4ffeda2ef866b0fef372849825a803296483b336 \
           -X github.com/prometheus/common/version.Branch=v2.20.0 \
           -X k8s.io/kube-state-metrics/v2/pkg/app.ClientGoVersion=$client_go_version" \
         -o /out/kube-state-metrics .

# Preserve the official runtime filesystem, non-root user, ports and entrypoint.
FROM registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.20.0@sha256:42cfe3723a5f058171c627537fb57a3ea0f26e4380fa18555a95cb1a1b4cfc5b
COPY --from=build --chmod=0755 /out/kube-state-metrics /kube-state-metrics
USER nobody
