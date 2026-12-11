# mikethefreak api (FastAPI). Build context: repo root (see compose.yaml).
FROM python:3.12.16-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY server/api/requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt
COPY VERSION /app/VERSION
COPY server/db/migrations /app/migrations
COPY server/api/mtf_api /app/mtf_api
COPY server/worker/rules.default.yaml /app/rules.default.yaml
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "--factory", "mtf_api.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
