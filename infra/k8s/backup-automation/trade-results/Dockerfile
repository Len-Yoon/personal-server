FROM python:3.12-alpine3.24@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4

RUN apk add --no-cache --upgrade age ca-certificates rclone \
    'sqlite-libs>=3.54.1-r1' 'musl>=1.2.6-r3' 'musl-utils>=1.2.6-r3' 'zlib>=1.3.2-r1' \
    'libcrypto3>=3.5.9-r2' 'libssl3>=3.5.9-r2' 'krb5-libs>=1.22.3-r0' \
    'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' \
    && pip install --no-cache-dir setuptools==84.0.0 wheel==0.48.0

WORKDIR /opt/personal-server
COPY --chmod=0555 infra/k8s/tools/trade-results-recovery.py infra/k8s/tools/trade-results-pvc-backup.py ./infra/k8s/tools/
COPY --chmod=0555 trade-results/app/ledger.py ./trade-results/app/ledger.py
USER 10001:10001
CMD ["python3", "-B", "infra/k8s/tools/trade-results-pvc-backup.py"]
