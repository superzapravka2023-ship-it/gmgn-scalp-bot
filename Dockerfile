FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/data

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# rebuild 2
COPY bot ./bot

RUN useradd --create-home --uid 10001 bot && mkdir -p /data && chown -R bot:bot /app /data
USER bot

CMD ["python", "-m", "bot"]
