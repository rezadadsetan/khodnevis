FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements-diarization.txt ./
ARG WITH_DIARIZATION=false
RUN pip install --no-cache-dir -r requirements.txt && \
    if [ "$WITH_DIARIZATION" = "true" ]; then pip install --no-cache-dir -r requirements-diarization.txt; fi
COPY app ./app
ENV DATA_DIR=/data HF_HOME=/models
VOLUME ["/data", "/models"]
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
