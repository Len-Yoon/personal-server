FROM python:3.12-alpine3.24@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4

RUN apk upgrade --no-cache \
    && apk add --no-cache --upgrade bash ca-certificates coreutils kubectl tzdata \
        'musl>=1.2.6-r3' 'musl-utils>=1.2.6-r3' 'zlib>=1.3.2-r1' 'krb5-libs>=1.22.3-r0' \
        'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' \
        'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' \
    && pip install --no-cache-dir setuptools==84.0.0 wheel==0.48.0 \
    && addgroup -S -g 10001 sre-audit \
    && adduser -S -u 10001 -G sre-audit -H -h /nonexistent sre-audit

COPY infra/k8s/tools/quarterly-sre-audit-runner.sh /opt/personal-server/quarterly-sre-audit-runner.sh
COPY infra/k8s/tools/validate-backup-evidence.py /opt/personal-server/validate-backup-evidence.py
RUN chmod 0555 /opt/personal-server/quarterly-sre-audit-runner.sh /opt/personal-server/validate-backup-evidence.py

USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["/opt/personal-server/quarterly-sre-audit-runner.sh"]
