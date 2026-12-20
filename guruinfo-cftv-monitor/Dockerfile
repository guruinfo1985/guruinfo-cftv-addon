FROM python:3.11-alpine

RUN apk add --no-cache ffmpeg tzdata

WORKDIR /app
COPY monitor.py /app/monitor.py

CMD ["python3", "-u", "/app/monitor.py"]
