FROM python:3.12-slim

WORKDIR /app

COPY backend/pyproject.toml /app/pyproject.toml
COPY backend/app /app/app
COPY backend/alembic /app/alembic
COPY backend/alembic.ini /app/alembic.ini
COPY Dataset /app/Dataset

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir .

ENV DATASET_DIR=/app/Dataset
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
