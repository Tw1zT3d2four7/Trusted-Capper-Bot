FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DB_PATH=/data/trusted_capper.db

RUN useradd --create-home --uid 1000 bot && mkdir /data && chown bot:bot /data

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot/ ./bot/
USER bot
VOLUME /data

CMD ["python", "-m", "bot.main"]
