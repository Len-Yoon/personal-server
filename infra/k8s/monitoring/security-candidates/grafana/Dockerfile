# linux/amd64. The upstream backend includes OpenFGA 1.23 and Go 1.26.12.
FROM grafana/grafana:13.2.9@sha256:cb1a08413deb73d42b7ff6af8850b53f6535b923dfc6e9b30bddb2a839450927 AS upstream

FROM upstream AS loki-plugin
USER root
ADD --checksum=sha256:b538bc68a54b23b8ab60c6e252962c3ffac255a45fa2d56c59abfedc58322f83 https://grafana.com/api/plugins/loki/versions/13.2.8/download?os=linux&arch=amd64 /tmp/loki.zip
RUN unzip -q /tmp/loki.zip -d /plugins \
    && test -s /plugins/loki/MANIFEST.txt \
    && chmod 0755 /plugins/loki/*_linux_amd64

FROM upstream
USER root
RUN apk add --no-cache --upgrade \
    'busybox>=1.37.0-r35' 'busybox-binsh>=1.37.0-r35' 'ssl_client>=1.37.0-r35' \
    'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' 'zlib>=1.4-r0' \
    'apk-tools>=3.0.15-r0' 'libapk>=3.0.15-r0' \
    && rm -rf /usr/share/grafana/data/plugins-bundled/loki
COPY --from=loki-plugin --chown=472:0 /plugins/loki/ /usr/share/grafana/data/plugins-bundled/loki/
# Grafana also installs these IDs asynchronously into its persistent plugin path.
ENV GF_PLUGINS_DISABLE_PLUGINS="grafana-postgresql-datasource,grafana-pyroscope-datasource,influxdb,jaeger,mssql,mysql,opentsdb,stackdriver,tempo,zipkin"
RUN set -eu; cd /usr/share/grafana/data/plugins-bundled; \
    for plugin in $(echo "$GF_PLUGINS_DISABLE_PLUGINS" | tr ',' ' '); do \
        test -f "$plugin/plugin.json"; rm -rf -- "$plugin"; \
    done; \
    for keep in prometheus loki elasticsearch; do test -s "$keep/MANIFEST.txt"; done
USER 472
