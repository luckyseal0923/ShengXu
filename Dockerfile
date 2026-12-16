FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SHENGXU_DATA=/data
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home --uid 10001 app && mkdir -p /data && chown app:app /data
ENV SHENGXU_VOICE_MODEL=/opt/shengxu/campplus.onnx
COPY server/voice_model.py ./server/voice_model.py
RUN python -m server.voice_model --install
COPY server ./server
COPY web ./web
USER app
EXPOSE 8765
CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8765"]
