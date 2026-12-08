FROM alpine:3.24.2@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6

RUN apk add --no-cache --upgrade \
    'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' \
    'libssl3>=3.5.10-r0' 'libcrypto3>=3.5.10-r0' \
    'musl>=1.2.6-r3' 'musl-utils>=1.2.6-r3' 'zlib>=1.3.2-r1'

# The dedicated provisioner helper Pod must explicitly request the UID it needs.
USER 65534:65534
