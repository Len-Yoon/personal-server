FROM python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929

RUN apk upgrade --no-cache \
    && apk add --no-cache --upgrade ca-certificates \
        'musl>=1.2.6-r3' 'musl-utils>=1.2.6-r3' 'zlib>=1.3.2-r1' 'krb5-libs>=1.22.3-r0' \
        'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' \
        'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' \
        'sqlite-libs>=3.54.1-r0' \
    && python -m pip install --no-cache-dir pip==26.3.1 setuptools==84.2.1 wheel==0.48.0 \
    && python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.11/ensurepip \
    && addgroup -S -g 10001 observations \
    && adduser -S -u 10001 -G observations -H -h /nonexistent observations

COPY infra/k8s/tools/slo-sample-summary.py /opt/observations/slo-sample-summary.py
COPY infra/k8s/tools/slo-observation-archive.py /opt/observations/slo-observation-archive.py
USER 10001:10001
WORKDIR /tmp
ENV PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "-B", "/opt/observations/slo-observation-archive.py"]
