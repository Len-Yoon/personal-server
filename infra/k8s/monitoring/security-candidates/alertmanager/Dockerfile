# Preserve the v0.35.1 UI and runtime while rebuilding Alertmanager and amtool.
FROM --platform=$BUILDPLATFORM golang:1.27.4@sha256:6c84d962396dfb090cedb41e7ec9e9f979888641bb159a317a2bcb11c4f99bd5 AS build

WORKDIR /src
ADD --checksum=sha256:b229c3d4791e9aaf9c836f54f386a5f939ab80380c899487421387ce565d861f https://codeload.github.com/prometheus/alertmanager/tar.gz/cc2a702d3833dcdb115465827b2820cdef8a0a38 /tmp/source.tar.gz
ADD --checksum=sha256:c1d5fc13bcfe8acac52993ce77378f60507c04a933182feb99524f948d6b1dd4 https://github.com/prometheus/alertmanager/releases/download/v0.35.1/alertmanager-web-ui-0.35.1.tar.gz /tmp/ui.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 \
    && tar -xzf /tmp/ui.tar.gz -C ui/app \
    && rm /tmp/source.tar.gz /tmp/ui.tar.gz

ENV GOTOOLCHAIN=local GODEBUG=http2client=0
RUN --mount=type=cache,target=/go/pkg/mod \
    go get golang.org/x/net@v0.62.0 && go mod verify

ARG TARGETARCH
ARG TARGETOS
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -mod=readonly -trimpath \
      -tags=netgo -ldflags="-s -w -X github.com/prometheus/common/version.Version=0.35.1 -X github.com/prometheus/common/version.Revision=cc2a702d3833dcdb115465827b2820cdef8a0a38" \
      -o /out/ ./cmd/alertmanager ./cmd/amtool

FROM quay.io/prometheus/alertmanager:v0.35.1@sha256:03d4e362b9948eee910802ddac55f9175b320862a2de1fdef5206c3213875a09
COPY --from=build /out/alertmanager /out/amtool /bin/
USER nobody
