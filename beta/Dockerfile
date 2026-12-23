FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir 'fastapi>=0.115,<1' 'uvicorn>=0.34,<1' 'websockets>=15,<17'
COPY relay.py .
COPY public public
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s CMD ["python","-c","import urllib.request;urllib.request.urlopen('http://127.0.0.1:8765/health')"]
CMD ["uvicorn","relay:app","--host","0.0.0.0","--port","8765","--workers","1","--ws-max-size","32768","--ws-max-queue","8","--ws-per-message-deflate","false","--no-access-log"]
