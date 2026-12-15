FROM debian:bookworm-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake
COPY data/handy/whisper-src.tar.gz /tmp/src.tgz
WORKDIR /src
RUN tar xzf /tmp/src.tgz --strip-components=1 && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_EXAMPLES=ON -DWHISPER_CURL=OFF && cmake --build build --target whisper-cli -j 4

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY deploy/linux.txt /tmp/linux.txt
RUN pip install --no-cache-dir -r /tmp/linux.txt
COPY --from=build /src/build/bin/whisper-cli /usr/local/bin/
COPY data/fa /opt/models/fa
COPY data/large-v3 /opt/models/large-v3
COPY data/handy/whisper-medium-q4_1.bin /opt/models/medium.bin
COPY data/voices/speaker.onnx /opt/models/voices/
COPY data/voices/sherpa-onnx-pyannote-segmentation-3-0 /opt/models/voices/sherpa-onnx-pyannote-segmentation-3-0
COPY app ./app
ENV DATA_DIR=/data SECOND_WHISPER_MODEL=/opt/models/large-v3 HOME=/tmp HF_HUB_OFFLINE=1 WHISPER_DEVICE=cpu WHISPER_COMPUTE_TYPE=int8 WHISPER_THREADS=6 WHISPER_MODEL=/opt/models/fa VOICE_MODELS_DIR=/opt/models/voices DIARIZATION_ENABLED=true DIARIZATION_MODEL=sherpa CLEANUP_PROVIDER=gemini CLEANUP_CHUNK_SEGMENTS=45 TRANSCRIPT_CLEANUP=true PYTHONDONTWRITEBYTECODE=1
RUN mkdir /data && chown 10001:10001 /data
USER 10001:10001
RUN whisper-cli --help && python -c "from app.pipeline import transcribe,diarize; assert diarize.available(); transcribe.get_model()"
EXPOSE 8080
CMD ["sh","-ec","test -n \"$APP_PASSWORD\" && test -w /data || exit 1; exec uvicorn app.main:app --host 0.0.0.0 --port 8080 --workers 1"]
