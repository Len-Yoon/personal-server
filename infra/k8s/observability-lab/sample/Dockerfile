FROM alpine:3.23.8@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2
RUN printf '%s\n' 'https://dl-cdn.alpinelinux.org/alpine/v3.23/main' > /tmp/sample-repositories \
    && apk add --upgrade --no-cache --repositories-file /tmp/sample-repositories \
        'busybox>=1.37.0-r31' 'busybox-binsh>=1.37.0-r31' 'ssl_client>=1.37.0-r31' \
        'busybox-extras>=1.37.0-r31' 'apk-tools>=3.0.11-r0' 'zlib>=1.4-r0' \
        'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' \
    && rm /tmp/sample-repositories
USER 10001:10001
