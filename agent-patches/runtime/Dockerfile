# VoCare AI Agent (FastAPI + E5 + BGE Reranker + Groq + Gemini STT/TTS + Anam)
# Linux x86_64 CPU-only container; macOS MLX packages are intentionally excluded.

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models \
    VOCARE_RAG_DEVICE=cpu \
    VOCARE_SPEECH_PROVIDER=gemini

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system vocare \
    && useradd --system --gid vocare --create-home vocare

WORKDIR /app

# Install CPU-only PyTorch first so pip does not pull CUDA wheels.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

COPY requirements-cloud.txt ./
RUN pip install --no-cache-dir -r requirements-cloud.txt

COPY app ./app
COPY data/rag/index ./data/rag/index

RUN mkdir -p /models /app/data/integration-anam /app/data/integration-unused \
    && chown -R vocare:vocare /app /models

USER vocare
EXPOSE 5187

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=5 \
  CMD python -c "import os, urllib.request; req = urllib.request.Request('http://127.0.0.1:5187/health', headers={'Authorization': 'Bearer ' + os.environ['VOCARE_AGENT_TOKEN']}); urllib.request.urlopen(req, timeout=3)"

# Single worker owns shared E5/BGE weights and in-memory session locks.
CMD ["uvicorn", "app.integration.server:create_app", "--factory", "--host", "0.0.0.0", "--port", "5187", "--workers", "1", "--no-access-log"]

