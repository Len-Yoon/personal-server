# This recipe targets linux/amd64. Keep each catalog archive and its signature intact.
FROM grafana/grafana:13.2.7@sha256:6a18782a9a4b67d468f98775c0e8ef6074c1f9f6e2556c3e21f15f326d4bcd79 AS upstream

FROM upstream AS plugin-bundles
USER root
ADD --checksum=sha256:747a575d6dbeb576c23a0dfe866ec97c55c4c60fdea32ba9c3aedff471bb7c58 https://grafana.com/api/plugins/mysql/versions/13.1.8/download?os=linux&arch=amd64 /tmp/mysql.zip
ADD --checksum=sha256:4101c8d4d1ed50f406bb2ae1fbe00e3751298647cefa7c2a70342fa8b331b656 https://grafana.com/api/plugins/mssql/versions/13.1.0/download?os=linux&arch=amd64 /tmp/mssql.zip
ADD --checksum=sha256:cd4b7a1c568baaca5a17139773b56cee7d80a5680a464d389f274903f27f5425 https://grafana.com/api/plugins/opentsdb/versions/13.0.9/download?os=linux&arch=amd64 /tmp/opentsdb.zip
ADD --checksum=sha256:16d89034f3635b971ededb78c25e3eeefceccd8421353883dad122e4444f852b https://grafana.com/api/plugins/loki/versions/13.2.6/download?os=linux&arch=amd64 /tmp/loki.zip
ADD --checksum=sha256:9911483a7bf2dc9dd0019d8ca87d1101e3ee2c24ae95e221f8bdbf827b7151e8 https://grafana.com/api/plugins/jaeger/versions/13.0.9/download?os=linux&arch=amd64 /tmp/jaeger.zip
ADD --checksum=sha256:9960729a53c221cb4bead3e487d674ddaab1912ad7d59a69fd88145ef7202375 https://grafana.com/api/plugins/grafana-postgresql-datasource/versions/14.0.0/download?os=linux&arch=amd64 /tmp/grafana-postgresql-datasource.zip
ADD --checksum=sha256:58a3a574ce405f53223f531046519bab1a9cf2103b537eb22ec2680631d7d9bc https://grafana.com/api/plugins/grafana-pyroscope-datasource/versions/13.0.11/download?os=linux&arch=amd64 /tmp/grafana-pyroscope-datasource.zip
RUN set -eu; \
    for archive in /tmp/*.zip; do \
        plugin="$(basename "$archive" .zip)"; \
        unzip -q "$archive" -d /plugins; \
        test -s "/plugins/$plugin/MANIFEST.txt"; \
    done; \
    find /plugins -name '*_linux_amd64' -type f -exec chmod 0755 {} +

FROM upstream
USER root
RUN apk add --no-cache --upgrade \
    'busybox>=1.37.0-r32' 'busybox-binsh>=1.37.0-r32' 'ssl_client>=1.37.0-r32' \
    'libcrypto3>=3.5.10-r0' 'libssl3>=3.5.10-r0' \
    && cd /usr/share/grafana/data/plugins-bundled \
    && rm -rf mysql mssql opentsdb loki jaeger grafana-postgresql-datasource grafana-pyroscope-datasource
COPY --from=plugin-bundles --chown=472:0 /plugins/ /usr/share/grafana/data/plugins-bundled/
USER 472
