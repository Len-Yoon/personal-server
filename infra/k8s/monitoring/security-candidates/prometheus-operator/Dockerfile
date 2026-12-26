# Preserve v0.95.2 and its chart contract while rebuilding the Operator and reloader.
FROM --platform=$BUILDPLATFORM golang:1.27.5@sha256:3e9fdd830830e9c6005d172aefd8a14aa1fd193c9975c6cb244b7810173f6d1a AS build

WORKDIR /src
ADD --checksum=sha256:1e3846889baae811aef006e387b883c77db8875dd5c3734f8c9e84de06575c17 https://codeload.github.com/prometheus-operator/prometheus-operator/tar.gz/refs/tags/v0.95.2 /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 && rm /tmp/source.tar.gz

ENV GOTOOLCHAIN=local
RUN --mount=type=cache,target=/go/pkg/mod \
    go get github.com/klauspost/compress@v1.20.2 golang.org/x/net@v0.64.0 go.opentelemetry.io/otel@v1.47.0 go.opentelemetry.io/otel/sdk@v1.47.0 go.opentelemetry.io/otel/trace@v1.47.0 \
    && go mod download golang.org/x/text && go mod download && go mod verify

ARG TARGETARCH
ARG TARGETOS
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -mod=readonly -buildvcs=false -trimpath \
        -ldflags="-s -X github.com/prometheus/common/version.Version=0.95.2 -X github.com/prometheus/common/version.Revision=a77fdf1862a4b99af15373607435d93af40d1646 -X github.com/prometheus/common/version.Branch=release-0.95" \
        -o /out/ ./cmd/operator ./cmd/prometheus-config-reloader

FROM quay.io/prometheus-operator/prometheus-operator:v0.95.2@sha256:7986c2afa118c9dea07d01c5e1a29555824582e92f6ee8607591d1a7178acf29 AS operator
COPY --from=build /out/operator /bin/operator
USER 65534

FROM quay.io/prometheus-operator/prometheus-config-reloader:v0.95.2@sha256:cc74ddedad4ab1c49446971f6d51302ad4303d8660a2018af925c7f62c114304 AS reloader
COPY --from=build /out/prometheus-config-reloader /bin/prometheus-config-reloader
USER nobody
