# syntax=docker/dockerfile:1
# The production API (talqin.core): the Quran, the streaming model's files, and recitations followed with the small
# model. No big model, no PyTorch. Built from the repo root by deploy/docker-compose.yml.
FROM python:3.11-slim

WORKDIR /app
COPY requirements-core.txt deploy/core-constraints.txt ./
RUN pip install --no-cache-dir -r requirements-core.txt -c core-constraints.txt

# The streaming model, the same files as the apps download (Hugging Face, tag v1.1), checked
ADD --checksum=sha256:98e32d735661baee2486fd90e36726e07e2a9e5a854c5c096feab7d5632db499 \
    https://huggingface.co/talqin/talqin-stream-warsh/resolve/v1.1/model.int8.onnx /app/models/talqin_stream_v1_1/
ADD --checksum=sha256:b8944ba102447d7feba5400ba59983ecddb329b239106e5900535be940050808 \
    https://huggingface.co/talqin/talqin-stream-warsh/resolve/v1.1/tokens.txt /app/models/talqin_stream_v1_1/

COPY talqin talqin
COPY data data

ENV STREAM_MODEL_DIR=/app/models/talqin_stream_v1_1 \
    PYTHONUNBUFFERED=1 \
    WORKERS=4
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn talqin.core.app:app --host 0.0.0.0 --port 8000 --workers \"$WORKERS\" --proxy-headers --forwarded-allow-ips '*' --ws-max-size 1048576"]
