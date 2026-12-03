FROM dr34m/tao-sync:not-for-use-pip-req as builder
WORKDIR /app
COPY . /app
ARG TARGETPLATFORM
RUN echo "$TARGETPLATFORM" > build-target.txt \
    && pip install --no-cache-dir -r requirements.txt \
    && pyinstaller taoSync.spec

FROM dr34m/tao-sync:not-for-use-alpine
VOLUME /app/data
WORKDIR /app
COPY --from=builder /app/dist/taoSync /app/
ENV TAO_PORT=8023 TAO_DATA_DIR=DEFAULT TAO_EXPIRES=2 TAO_LOG_LEVEL=1 TAO_CONSOLE_LEVEL=2 TAO_LOG_SAVE=7 TAO_TASK_SAVE=0 TAO_TASK_TIMEOUT=72 TAO_ALIYUN_AUTH_SERVER="https://taoapi.dr34m.cn" TZ=Asia/Shanghai
EXPOSE 8023 8025
CMD ["./taoSync"]
