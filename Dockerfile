FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# FFmpeg и шрифты понадобятся начиная с этапа 4 (нарезка, субтитры, баннеры)
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p storage/sources storage/clips storage/thumbnails storage/banners \
             storage/temporary storage/exports storage/logs storage/data

CMD ["python", "-m", "app.bot.main"]
