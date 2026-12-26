# This recipe targets linux/amd64. Keep each catalog archive and its signature intact.
FROM grafana/grafana:13.2.7@sha256:6a18782a9a4b67d468f98775c0e8ef6074c1f9f6e2556c3e21f15f326d4bcd79 AS upstream

FROM upstream AS plugin-bundles
USER root
ADD --checksum=sha256:747a575d6dbeb576c23a0dfe866ec97c55c4c60fdea32ba9c3aedff471bb7c58 https://grafana.com/api/plugins/mysql/versions/13.1.8/download?os=linux&arch=amd64 /tmp/mysql.zip
ADD --checksum=sha256:4101c8d4d1ed50f406bb2ae1fbe00e3751298647cefa7c2a70342fa8b331b656 https://grafana.com/api/plugins/mssql/versions/13.1.0/download?os=linux&arch=amd64 /tmp/mssql.zip
ADD --checksum=sha256:cd4b7a1c568baaca5a17139773b56cee7d80a5680a464d389f274903f27f5425 https://grafana.com/api/plugins/opentsdb/versions/13.0.9/download?os=linux&arch=amd64 /tmp/opentsdb.zip
ADD --checksum=sha256:16d89034f3635b971ededb78c25e3eeefceccd8421353883dad122e4444f852b https://grafana.com/api/plugins/loki/versions/13.2.6/download?os=linux&arch=amd64 /tmp/loki.zip
ADD --checksum=sha256:9911483a7bf2dc9dd0019d8ca87d1101e3ee2c24ae95e221f8bdbf827b7151e8 https://grafana.com/api/plugins/jaeger/versions/13.0.9/download?os=linux&arch=amd64 /tmp/jaeger.zip
ADD --checksum=sha256:58a3a574ce405f53223f531046519bab1a9cf2103b537eb22ec2680631d7d9bc https://grafana.com/api/plugins/grafana-pyroscope-datasource/versions/13.0.11/download?os=linux&arch=amd64 /tmp/grafana-pyroscope-datasource.zip
RUN set -eu; \
    for archive in /tmp/*.zip; do \
        plugin="$(basename "$archive" .zip)"; \
        unzip -q "$archive" -d /plugins; \
        test -s "/plugins/$plugin/MANIFEST.txt"; \
    done; \
    find /plugins -name '*_linux_amd64' -type f -exec chmod 0755 {} +

# Rebuild the same Grafana source and keep the pinned Kubernetes module family.
FROM golang:1.26.11-alpine@sha256:f496f8c537ed506626ee1a6913afb32c45068a48697163c088f604cc775a0c38 AS patched-backend
RUN apk add --no-cache bash git make build-base
WORKDIR /src
ADD --checksum=sha256:116a2c30dce9ee688b95cd2ac6a7c4df139b5b60b53c4c8c549736a30a49731e https://codeload.github.com/grafana/grafana/tar.gz/19c0190bc45d13529e1a986a20247c832d469895 /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1
# OpenFGA uses Level only to gate optional info diagnostics. Keep their evaluation
# enabled and let existing Grafana per-sink and per-logger filters control output.
RUN printf '\nfunc (l *ZanzanaLogger) Level() zapcore.Level { return zapcore.DebugLevel }\n' \
    >> ./pkg/services/authz/zanzana/logger/logger.go
ENV GOTOOLCHAIN=local GODEBUG=http2client=0
RUN --mount=type=cache,id=ps-grafana-module-20261208,target=/go/pkg/mod \
    go get github.com/openfga/openfga@v1.23.0 \
    && go work edit \
      -replace=k8s.io/api=k8s.io/api@v0.36.2 \
      -replace=k8s.io/apimachinery=k8s.io/apimachinery@v0.36.2 \
      -replace=k8s.io/client-go=k8s.io/client-go@v0.36.2 \
      -replace=k8s.io/streaming=k8s.io/streaming@v0.36.2 \
      -replace=k8s.io/kube-openapi=k8s.io/kube-openapi@v0.0.0-20260317180543-43fb72c5454a \
      -replace=k8s.io/utils=k8s.io/utils@v0.0.0-20260210185600-b8788abfbbc2 \
    && go mod verify
RUN --mount=type=cache,id=ps-grafana-module-20261208,target=/go/pkg/mod \
    --mount=type=cache,id=ps-grafana-go-build-20261208,target=/root/.cache/go-build \
    make build-go GO_BUILD_TAGS=oss WIRE_TAGS=oss OS=linux ARCH=amd64 COMMIT_SHA=19c0190bc45d13529e1a986a20247c832d469895 BUILD_BRANCH=release-13.2.7 SOURCE_DATE_EPOCH=1795542476 \
    && go version -m ./bin/linux/amd64/grafana | awk '$1 == "dep" && $2 == "github.com/openfga/openfga" && $3 == "v1.23.0" { fixed = 1 } END { exit !fixed }'

# A verified production OCI layout can override grafana-runtime for plugin-only updates.
FROM upstream AS grafana-runtime
USER root
RUN apk add --no-cache --upgrade \
    'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' \
    'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' \
    && plugins=/usr/share/grafana/data/plugins-bundled \
    && test -d "$plugins" \
    && rm -rf "$plugins/mysql" "$plugins/mssql" "$plugins/opentsdb" \
        "$plugins/loki" "$plugins/jaeger" "$plugins/grafana-pyroscope-datasource"
COPY --from=plugin-bundles --chown=472:0 /plugins/ /usr/share/grafana/data/plugins-bundled/
COPY --from=patched-backend --chown=472:0 --chmod=0755 /src/bin/linux/amd64/grafana /usr/share/grafana/bin/grafana
USER 472

FROM upstream AS postgresql-plugin
USER root
ADD --checksum=sha256:7c1afcd550ba1887bd5de6d30674e3ce7ccd452c39639e2488db9a53b34d9d27 https://grafana.com/api/plugins/grafana-postgresql-datasource/versions/14.1.0/download?os=linux&arch=amd64 /tmp/grafana-postgresql-datasource.zip
RUN unzip -q /tmp/grafana-postgresql-datasource.zip -d /plugins \
    && test -s /plugins/grafana-postgresql-datasource/MANIFEST.txt \
    && find /plugins -name '*_linux_amd64' -type f -exec chmod 0755 {} +

FROM grafana-runtime
USER root
RUN apk add --no-cache --upgrade 'zlib>=1.4-r0' \
    && rm -rf /usr/share/grafana/data/plugins-bundled/grafana-postgresql-datasource
COPY --from=postgresql-plugin --chown=472:0 /plugins/grafana-postgresql-datasource/ /usr/share/grafana/data/plugins-bundled/grafana-postgresql-datasource/
USER 472
