FROM python:3.11-slim

WORKDIR /app

# libfribidi0: ให้ Pillow จัดสระ/วรรณยุกต์ไทยถูกตำแหน่ง ในรูปสรุปนับแชท (bot/chat_image.py)
RUN apt-get update && apt-get install -y --no-install-recommends libfribidi0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot/ ./bot/

CMD ["python", "-u", "bot/main.py"]
