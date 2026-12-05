FROM python:3.12-slim

WORKDIR /workspace

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/workspace

COPY backend/requirements.txt /workspace/backend/requirements.txt

RUN pip install --no-cache-dir -r /workspace/backend/requirements.txt

COPY config /workspace/config
COPY backend /workspace/backend
COPY worker /workspace/worker
COPY scripts /workspace/scripts

EXPOSE 8000

CMD ["sh", "-c", "cd /workspace/backend && alembic upgrade head && cd /workspace && uvicorn backend.app.main:app --host 0.0.0.0 --port 8000"]
