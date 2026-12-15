# syntax=docker/dockerfile:1
# The production API (talqin.core): the Quran, the streaming model's files (the recorder cuts the shared
# recordings with it). No big model, no PyTorch. Built from the repo root by deploy/docker-compose.yml.
FROM python:3.11-slim

WORKDIR /app
COPY requirements-core.txt deploy/core-constraints.txt ./
RUN pip install --no-cache-dir -r requirements-core.txt -c core-constraints.txt

# The streaming model, the same files as the apps download (Talqin's R2 bucket, model/v1.1-opt: v1.1 optimized ahead
# by onnxruntime, talqin-mobile's tool/optimize_model.py: loads in half the time, hears the same), checked
ADD --checksum=sha256:9b4b87702c76efaeecd63415a567a95048bc276c4c413785370c36639f4d6f4c \
    https://quran-images.talqin.app/model/v1.1-opt/model.int8.onnx /app/models/talqin_stream_v1_1/
ADD --checksum=sha256:b8944ba102447d7feba5400ba59983ecddb329b239106e5900535be940050808 \
    https://quran-images.talqin.app/model/v1.1-opt/tokens.txt /app/models/talqin_stream_v1_1/

COPY talqin talqin
COPY data data

ENV STREAM_MODEL_DIR=/app/models/talqin_stream_v1_1 \
    PYTHONUNBUFFERED=1 \
    WORKERS=4
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn talqin.core.app:app --host 0.0.0.0 --port 8000 --workers \"$WORKERS\" --proxy-headers --forwarded-allow-ips '*' --ws-max-size 1048576"]
