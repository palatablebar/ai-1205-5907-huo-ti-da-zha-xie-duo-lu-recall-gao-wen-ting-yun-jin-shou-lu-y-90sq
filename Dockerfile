FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    CRAB_DB_PATH=/app/var/crab_recall.db \
    CRAB_PORT=8000

COPY src/ /app/src/
COPY docs /app/docs
COPY tests /app/tests
COPY configs/ /app/configs/
COPY sample_data/ /app/sample_data/

RUN mkdir -p /app/var

EXPOSE 8000

CMD ["python3", "-m", "crab_cold_recall.server"]
