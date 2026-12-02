FROM --platform=$BUILDPLATFORM alpine:3.21 AS release
ARG TARGETARCH
RUN apk add --no-cache ca-certificates curl
WORKDIR /release
RUN set -eu; \
    version=2026.11.29.1052; \
    case "$TARGETARCH" in \
        amd64) digest=eff8b3b4abe76a722377bd6ddf601a2083c4d09441bf8d93ff202ff33fed945a ;; \
        arm64) digest=fa8bee30b48c242e8370cea75ba8016c871f116905dd0ad85153fdc4b61ba273 ;; \
        *) echo "Unsupported wb2api architecture: $TARGETARCH (use amd64 or arm64)" >&2; exit 1 ;; \
    esac; \
    curl --fail --show-error --silent --location --retry 3 \
        --connect-timeout 15 --max-time 120 --output wb2api.zip \
        "https://github.com/misakano7545/workbuddy2api-panel/releases/download/v${version}/wb2api-panel-${version}-linux-${TARGETARCH}.zip"; \
    echo "$digest  wb2api.zip" | sha256sum -c -; \
    unzip -q wb2api.zip wb2api; \
    chmod 755 wb2api

FROM alpine:3.21
ARG UID=1000
ARG GID=1000
RUN apk add --no-cache ca-certificates tzdata && \
    addgroup -g "$GID" wbuser && adduser -D -u "$UID" -G wbuser wbuser && \
    mkdir -p /app/auths /app/data /app/logs && chown -R wbuser:wbuser /app
WORKDIR /app
COPY --from=release /release/wb2api /app/wb2api
COPY LICENSE /usr/share/licenses/wb2api/LICENSE
USER wbuser
ENV TZ=Asia/Shanghai
EXPOSE 7863
ENTRYPOINT ["/app/wb2api"]
