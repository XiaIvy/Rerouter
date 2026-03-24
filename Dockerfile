FROM python:3.9

WORKDIR /app

COPY requirements.txt ./

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl gnupg \
    && update-ca-certificates \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

ENV PIP_SYSTEM_CERTS=1

RUN pip install --no-cache-dir -r requirements.txt

COPY main.py webhook_server.py ./

CMD ["gunicorn", "-b", "0.0.0.0:8080", "webhook_server:app", "--workers=2", "--timeout=300", "--log-level=info"]

