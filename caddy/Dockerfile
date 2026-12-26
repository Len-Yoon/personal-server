FROM caddy:2.11.9-builder@sha256:cda07fe9d82728c7ac44d844306d435e98131423dc7b114f05a8a8ecfff94707 AS builder

RUN GOTOOLCHAIN=go1.27.5 xcaddy build v2.11.9 \
    --with github.com/caddy-dns/cloudflare@a8737d095ad5a48ca031cea6ab704057dbc2d250 \
    --replace github.com/smallstep/certificates=github.com/smallstep/certificates@v0.30.3-0.20261105213751-6d5a251fbe01 \
    --replace go.step.sm/crypto=go.step.sm/crypto@v0.92.0 \
    --replace go.opentelemetry.io/otel/sdk/log=go.opentelemetry.io/otel/sdk/log@v1.47.0 \
    --replace github.com/klauspost/compress=github.com/klauspost/compress@v1.20.2 \
    --replace golang.org/x/net=golang.org/x/net@v0.64.0

FROM caddy:2.11.9@sha256:4851e54a46b206517c574821bb5cc67f170d2156041e9fbc4c9193b45e84a75b

RUN apk upgrade --no-cache \
    && apk add --no-cache --upgrade 'brotli-libs>=1.2.1-r0' \
    && addgroup -S -g 10001 app \
    && adduser -S -D -H -u 10001 -G app app \
    && mkdir -p /data /config \
    && chown -R 10001:10001 /data /config /etc/caddy

COPY --from=builder --chown=10001:10001 /usr/bin/caddy /usr/bin/caddy
COPY --chown=10001:10001 Caddyfile /etc/caddy/Caddyfile

USER 10001:10001
