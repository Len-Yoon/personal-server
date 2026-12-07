FROM python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929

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
