FROM python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929

RUN apk add --no-cache --upgrade age ca-certificates rclone \
    'musl>=1.2.6-r3' 'musl-utils>=1.2.6-r3' 'zlib>=1.3.2-r1' \
    'libcrypto3>=3.5.9-r2' 'libssl3>=3.5.9-r2' 'krb5-libs>=1.22.3-r0' \
    'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' \
    && pip install --no-cache-dir setuptools==84.0.0 wheel==0.48.0

WORKDIR /opt/personal-server
COPY infra/k8s/tools/trade-results-recovery.py infra/k8s/tools/trade-results-pvc-backup.py ./infra/k8s/tools/
COPY trade-results/app/ledger.py ./trade-results/app/ledger.py
USER 10001:10001
CMD ["python3", "-B", "infra/k8s/tools/trade-results-pvc-backup.py"]
