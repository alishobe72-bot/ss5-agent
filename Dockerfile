FROM python:3.12-slim
# ffmpeg is needed for rendering videos and thumbnails
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Chats, accounts and videos are stored here. Mount a persistent disk at /data, or they are lost on restart.
ENV DATA_DIR=/data
RUN mkdir -p /data
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}"]
