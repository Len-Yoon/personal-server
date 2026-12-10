FROM python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929

LABEL org.opencontainers.image.source="https://github.com/Len-Yoon/personal-server"
LABEL org.opencontainers.image.title="youtube-memo"
LABEL org.opencontainers.image.description="Personal Server YouTube memo service"
LABEL org.opencontainers.image.vendor="Len-Yoon"
LABEL org.opencontainers.image.url="https://github.com/Len-Yoon/personal-server"
LABEL org.opencontainers.image.documentation="https://github.com/Len-Yoon/personal-server#readme"

WORKDIR /app

COPY requirements.txt .

RUN apk add --no-cache --upgrade 'musl>=1.2.6-r3' 'musl-utils>=1.2.6-r3' 'zlib>=1.3.2-r1' 'krb5-libs>=1.22.3-r0' \
        'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' \
        'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' 'sqlite-libs>=3.54.1-r0' \
    && python -m pip install --no-cache-dir pip==26.3.1 setuptools==84.2.1 wheel==0.48.0 \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.11/ensurepip

RUN addgroup -S -g 10001 app && adduser -S -u 10001 -G app app
COPY --chown=10001:10001 . .
RUN mkdir -p /app/data/logs && chown -R 10001:10001 /app/data
USER 10001:10001

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]
