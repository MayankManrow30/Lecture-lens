FROM python:3.12-slim

WORKDIR /app

COPY server/requirements.txt ./server/requirements.txt
RUN pip install --no-cache-dir -r ./server/requirements.txt

COPY server ./server
COPY dashboard ./dashboard
COPY dist-extension ./dist-extension
COPY PRIVACY.md ./PRIVACY.md

ENV PORT=8000
ENV HOST=0.0.0.0
ENV DB_PATH=/app/data/lecturelens.db
ENV ALLOW_OFFLINE_FALLBACK=true

RUN mkdir -p /app/data

WORKDIR /app/server
EXPOSE 8000

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
