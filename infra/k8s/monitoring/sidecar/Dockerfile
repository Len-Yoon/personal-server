FROM quay.io/kiwigrid/k8s-sidecar:2.14.3@sha256:52d311dcedd587421a236c4d6c621f05614c40a51386e955e0699dca97ec0880
USER 0:0
RUN apk upgrade --no-cache \
    && apk add --no-cache --upgrade 'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' 'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' \
        'sqlite-libs>=3.54.1-r0' \
    && /app/.venv/bin/python -m pip uninstall --yes pip \
    && /usr/local/bin/python3.14 -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.14/ensurepip \
    && /app/.venv/bin/python -c 'import importlib.util, urllib3; assert importlib.util.find_spec("pip") is None; assert urllib3.__version__ == "2.8.0"'
USER 65534:65534
