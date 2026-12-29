# linux/amd64. Keep the signed package inventory for offline security checks.
FROM alpine:3.25.1@sha256:4982316723c1242097cdb63f1362899011d8f95168da8a619a774453b7d9e1c1 AS package
ADD --checksum=sha256:5822fd18865b838db1b7a803084e9c54c72055d6d471d2482ac2444315a6a41d https://dl-cdn.alpinelinux.org/alpine/v3.25/main/x86_64/busybox-static-1.38.0-r13.apk /tmp/busybox.apk
RUN apk --no-network verify /tmp/busybox.apk \
    && apk --root /out --initdb --keys-dir /etc/apk/keys --no-network --no-scripts add /tmp/busybox.apk \
    && echo 'd8183ca90f7fa4baec8cdb03f1922fd4926d618c56748a68f956ec56d74e0342  /out/bin/busybox.static' | sha256sum -c -

FROM scratch
COPY --from=package /out/bin/busybox.static /bin/chown
COPY --from=package /out/lib/apk/db/installed /lib/apk/db/installed
COPY --from=package /etc/alpine-release /etc/alpine-release
ENV PATH=/bin
USER 65534:65534
ENTRYPOINT ["/bin/chown"]
