
FROM python:3.12-slim

WORKDIR /srv

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
    && echo "Types: deb" > /etc/apt/sources.list.d/pgdg.sources \
    && echo "URIs: https://apt.postgresql.org/pub/repos/apt" >> /etc/apt/sources.list.d/pgdg.sources \
    && echo "Suites: bookworm-pgdg" >> /etc/apt/sources.list.d/pgdg.sources \
    && echo "Components: main" >> /etc/apt/sources.list.d/pgdg.sources \
    && echo "Signed-By: /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc" >> /etc/apt/sources.list.d/pgdg.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-18 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["sh","-c","uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
