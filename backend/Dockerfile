FROM python:3.12-slim-bookworm AS backend-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH="/usr/lib/postgresql/17/bin:$PATH"

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl --fail --silent --show-error -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-17 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system vocare \
    && useradd --system --gid vocare --create-home vocare

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY experiments/persona_adaptation/interaction_profile.py experiments/persona_adaptation/cycle_strategy.py experiments/persona_adaptation/chat_cycle.py ./experiments/persona_adaptation/
COPY experiments/persona_adaptation/dynamic_profile.py experiments/persona_adaptation/offline_adaptation.py experiments/persona_adaptation/fixtures.py ./experiments/persona_adaptation/
COPY scripts ./scripts
COPY docker/entrypoint.sh /usr/local/bin/vocare-entrypoint

RUN chmod 755 /usr/local/bin/vocare-entrypoint \
    && mkdir -p /backups /memory-data \
    && chown -R vocare:vocare /app /backups /memory-data

USER vocare
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3)"

ENTRYPOINT ["vocare-entrypoint"]


# Explicit opt-in target. Mount the two verified Mobile models read-only at runtime.
FROM backend-base AS medication-ocr
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
COPY experiments/medication_ocr/common/requirements.txt /opt/vocare-ocr/requirements.txt
RUN python -m venv /opt/vocare-ocr/venv \
    && /opt/vocare-ocr/venv/bin/pip install --no-cache-dir -r /opt/vocare-ocr/requirements.txt
COPY app/medication_document_worker.py /opt/vocare-ocr/backend/app/
COPY experiments/medication_ocr/common/document_draft.py experiments/medication_ocr/common/recognize.py experiments/medication_ocr/common/recognize_medication_document.py /opt/vocare-ocr/backend/experiments/medication_ocr/common/
COPY experiments/medication_ocr/medication_bag/extract_fields.py /opt/vocare-ocr/backend/experiments/medication_ocr/medication_bag/
COPY experiments/medication_ocr/medication_list/extract_medication_list.py /opt/vocare-ocr/backend/experiments/medication_ocr/medication_list/
COPY experiments/medication_ocr/prescription/extract_prescription.py /opt/vocare-ocr/backend/experiments/medication_ocr/prescription/
ENV PYTHONPATH=/opt/vocare-ocr \
    VOCARE_MEDICATION_DRAFT_PYTHON=/opt/vocare-ocr/venv/bin/python \
    VOCARE_MEDICATION_DRAFT_DET_MODEL=/opt/vocare-models/PP-OCRv5_mobile_det \
    VOCARE_MEDICATION_DRAFT_REC_MODEL=/opt/vocare-models/PP-OCRv5_mobile_rec \
    PADDLE_PDX_CACHE_HOME=/tmp/vocare-paddlex \
    MPLCONFIGDIR=/tmp/vocare-matplotlib
USER vocare

FROM backend-base AS standard
