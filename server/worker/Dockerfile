# mikethefreak worker (trips, rules, notifications). Build context: repo root.
FROM python:3.12.16-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY server/worker/requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt
COPY VERSION /app/VERSION
COPY server/worker/mtf_worker /app/mtf_worker
COPY server/worker/rules.default.yaml /app/rules.default.yaml
USER 10001:10001
CMD ["python", "-m", "mtf_worker"]
