FROM --platform=$BUILDPLATFORM golang:1.27.5@sha256:3e9fdd830830e9c6005d172aefd8a14aa1fd193c9975c6cb244b7810173f6d1a AS build
WORKDIR /src
ADD --checksum=sha256:329f02a71a0bb007e7e700f12ff724b019415730fb60bdf724bf2b28f3d5f223 https://codeload.github.com/prometheus/node_exporter/tar.gz/refs/tags/v1.13.1 /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 && rm /tmp/source.tar.gz
ENV GOTOOLCHAIN=local GODEBUG=http2client=0
ARG TARGETARCH
ARG TARGETOS
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    go get golang.org/x/net@v0.64.0 && go mod verify \
    && CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -mod=readonly -trimpath \
    -ldflags="-s -w -X github.com/prometheus/common/version.Version=1.13.1" -o /out/node_exporter .

FROM quay.io/prometheus/node-exporter:v1.13.1-distroless@sha256:dbc46b5381ae47c5634a6ad16d7b4862191979b0ba4f4cfbdee85e5aa2fcd1e3
COPY --from=build /out/node_exporter /bin/node_exporter
USER 65534:65534
