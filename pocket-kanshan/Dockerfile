FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir fastapi python-multipart httpx "websockets>=14,<17" "qrcode[pil]>=8,<9" "OpenCC>=1.1.9,<2" uvicorn python-dotenv av numpy
COPY . .
ENV PORT=8080 HANDHELD_DATABASE_PATH=/data/handheld.sqlite3 TOY_DATABASE_PATH=/data/toy.sqlite3
RUN mkdir -p /data
EXPOSE 8080
CMD ["sh","-c","exec python -m uvicorn handheld.app:app --host 0.0.0.0 --port ${PORT:-8080} --no-access-log"]
