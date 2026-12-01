FROM alpine:3.21
ARG UID=1000
ARG GID=1000
RUN apk add --no-cache ca-certificates tzdata && \
    addgroup -g "$GID" wbuser && adduser -D -u "$UID" -G wbuser wbuser && \
    mkdir -p /app/auths /app/data /app/logs && chown -R wbuser:wbuser /app
WORKDIR /app
COPY --chown=wbuser:wbuser wb2api /app/wb2api
USER wbuser
ENV TZ=Asia/Shanghai
EXPOSE 7863
ENTRYPOINT ["/app/wb2api"]
