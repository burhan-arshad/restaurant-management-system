FROM python:3.12-slim-bookworm
# postgresql-client 15 = la misma version que la base de datos del compose (para pg_dump)
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY alembic.ini ./
COPY app ./app
COPY migrations ./migrations
COPY static ./static
RUN useradd --system --uid 10001 starops && mkdir -p /data && chown starops /data
USER starops
# UN solo proceso: los avisos en directo y los limites de intentos viven en memoria
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
