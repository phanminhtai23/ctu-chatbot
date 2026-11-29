FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY config.py key_queue.py openai_api.py server.py ./
USER 65534
CMD ["python", "server.py"]
