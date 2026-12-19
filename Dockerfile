# Mega Man Powered Up replacement server
#
# The image holds only the code. Levels, pages and players live in PostgreSQL (MMPU_DATABASE_URL);
# the images, a copy of every upload and the request log live in a volume mounted at /data.
# Fill both once with the "import" command (see README.md and docker-compose.yml).

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MMPU_DATA_DIR=/data \
    MMPU_DATABASE_URL=postgresql://mmpu:mmpu@database:5432/mmpu \
    MMPU_ARCHIVE_DIR=/archive \
    MMPU_HTTP_PORT=80 \
    MMPU_DNS_PORT=53

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY mmpu_server ./mmpu_server
COPY tests ./tests

VOLUME ["/data"]
EXPOSE 80/tcp 53/udp

ENTRYPOINT ["python", "-m", "mmpu_server"]
CMD ["serve"]
