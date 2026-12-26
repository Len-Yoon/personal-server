FROM python:3.11-alpine3.24@sha256:d9368b3a5ac59afea7b5d4f2e2aea0941dbf9fdee9c369c5bec00b98244bc929

WORKDIR /app

RUN apk upgrade --no-cache \
    && apk add --no-cache --upgrade 'sqlite-libs>=3.54.1-r1' 'busybox>=1.37.0-r35' 'busybox-binsh>=1.37.0-r35' 'ssl_client>=1.37.0-r35' \
    && python -m pip install --no-cache-dir pip==26.3.1 setuptools==84.2.1 wheel==0.48.0 \
    && python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.11/ensurepip \
    && addgroup -S -g 10001 relay \
    && adduser -S -u 10001 -G relay -H -h /nonexistent relay
COPY --chown=10001:10001 app ./app

USER 10001:10001
EXPOSE 8080

CMD ["python", "-m", "app.main"]
