# syntax=docker/dockerfile:1
# The production API (talqin.core): the Quran, the streaming model's files (the recorder cuts the shared
# recordings with it). No big model, no PyTorch. Built from the repo root by deploy/docker-compose.yml.
FROM python:3.11-slim

WORKDIR /app
COPY requirements-core.txt deploy/core-constraints.txt ./
RUN pip install --no-cache-dir -r requirements-core.txt -c core-constraints.txt

# The streaming model, the same files as the apps download (v1.1, optimized ahead by onnxruntime with talqin-app's
# tool/optimize_model.py: loads in half the time, hears the same), checked
ARG STREAM_MODEL_URL=https://huggingface.co/TalqinApp/talqin-zipformer-warsh/resolve/v1.1
ADD --checksum=sha256:9b4b87702c76efaeecd63415a567a95048bc276c4c413785370c36639f4d6f4c \
    ${STREAM_MODEL_URL}/model.int8.onnx /app/models/talqin_stream_v1_1/
ADD --checksum=sha256:b8944ba102447d7feba5400ba59983ecddb329b239106e5900535be940050808 \
    ${STREAM_MODEL_URL}/tokens.txt /app/models/talqin_stream_v1_1/

COPY talqin talqin
COPY data data

ENV STREAM_MODEL_DIR=/app/models/talqin_stream_v1_1 \
    STREAM_MODEL_URL=${STREAM_MODEL_URL} \
    PYTHONUNBUFFERED=1 \
    WORKERS=4
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn talqin.core.app:app --host 0.0.0.0 --port 8000 --workers \"$WORKERS\" --proxy-headers --forwarded-allow-ips '*' --ws-max-size 1048576"]
