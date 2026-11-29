FROM python:3.12-slim

WORKDIR /app

ENV LANGSMITH_TRACING=false \
    LANGCHAIN_TRACING=false \
    LANGCHAIN_TRACING_V2=false \
    LANGSMITH_OTEL_ENABLED=false \
    OTEL_SDK_DISABLED=true \
    OTEL_TRACES_EXPORTER=none \
    OTEL_METRICS_EXPORTER=none \
    OTEL_LOGS_EXPORTER=none

COPY requirements.txt constraints-runtime.txt ./
RUN PIP_CONFIG_FILE=/dev/null python -m pip \
    --isolated --disable-pip-version-check install \
    --index-url https://pypi.org/simple \
    --only-binary=:all: --no-cache-dir \
    -r requirements.txt \
    && python -m pip check

COPY app/ ./app/

CMD ["python", "-m", "app.main"]
