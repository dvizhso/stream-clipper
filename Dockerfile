FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# FFmpeg нужен для анализа и сборки видео, шрифты — для субтитров (libass).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Необязательное локальное распознавание речи (субтитры): docker compose build --build-arg INSTALL_SPEECH=1
ARG INSTALL_SPEECH=0
COPY requirements-speech.txt ./
RUN if [ "$INSTALL_SPEECH" = "1" ]; then pip install --no-cache-dir -r requirements-speech.txt; fi

COPY . .

RUN mkdir -p storage/sources storage/incoming storage/clips storage/thumbnails storage/banners \
             storage/temporary storage/exports storage/logs storage/data

# Порт локального HTTP-сервера: OAuth-callback TikTok/Instagram, /media для Reels, /health
EXPOSE 8080

CMD ["python", "-m", "app.bot.main"]
