FROM python:3.12-alpine3.24@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4

RUN apk upgrade --no-cache \
    && apk add --no-cache --upgrade age bash ca-certificates coreutils findutils flock kubectl 'rclone>=1.75.2-r0' sqlite tar \
        'musl>=1.2.6-r3' 'musl-utils>=1.2.6-r3' 'zlib>=1.3.2-r1' 'krb5-libs>=1.22.3-r0' \
        'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' \
        'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' \
    && ln -s /bin/cat /usr/bin/cat \
    && pip install --no-cache-dir setuptools==84.0.0 wheel==0.48.0 \
    && addgroup -S -g 10001 portal-backup \
    && adduser -S -u 10001 -G portal-backup -H -h /nonexistent portal-backup

COPY infra/k8s/tools/portal-pvc-backup-verify.sh /opt/personal-server/portal-pvc-backup-verify.sh
COPY --chmod=0555 infra/k8s/tools/portal-online-snapshot.py /opt/personal-server/portal-online-snapshot.py
COPY infra/k8s/tools/validate-backup-evidence.py /opt/personal-server/validate-backup-evidence.py
COPY --chmod=0555 infra/k8s/tools/pvc_backup_retention.py /opt/personal-server/pvc_backup_retention.py
RUN chmod 0555 /opt/personal-server/portal-pvc-backup-verify.sh /opt/personal-server/validate-backup-evidence.py

USER 10001:10001
WORKDIR /work
ENTRYPOINT ["/opt/personal-server/portal-pvc-backup-verify.sh", "--go"]
