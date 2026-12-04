#!/bin/bash
# Start this checkout with real PaddleOCR document recognition (compose.ocr.yaml) after verifying the model weights.
set -euo pipefail
cd "$(dirname "$0")"

MANIFEST=backend/experiments/medication_ocr/MODELS.SHA256SUMS
MODELS="${VOCARE_OCR_MODEL_DIR:-backend/experiments/medication_ocr/common/artifacts/models/official_models}"

if [[ ! -d "$MODELS" ]] || ! (cd "$MODELS" && shasum -a 256 -c "$OLDPWD/$MANIFEST" >/dev/null 2>&1); then
  cat >&2 <<MSG
找不到或無法驗證 PP-OCRv5 Mobile 模型：$MODELS
模型權重不在 Git 中，請把官方 PP-OCRv5_mobile_det 與 PP-OCRv5_mobile_rec 推論模型放到上述資料夾
（或以 VOCARE_OCR_MODEL_DIR 指定），每個資料夾含 inference.json、inference.pdiparams、inference.yml，
並須與 $MANIFEST 的 SHA-256 完全一致。不一致時不會啟動，也不會改用其他模型或假資料。
MSG
  [[ -d "$MODELS" ]] && (cd "$MODELS" && shasum -a 256 -c "$OLDPWD/$MANIFEST" 2>&1 | grep -v ': OK$' >&2) || true
  exit 1
fi
export VOCARE_OCR_MODEL_DIR="$(cd "$MODELS" && pwd)"
echo "模型已驗證：$VOCARE_OCR_MODEL_DIR"

if [[ ! -f .env ]]; then
  umask 077
  printf 'JWT_SECRET=%s\nDEMO_MODE=true\n' "$(openssl rand -hex 32)" > .env
  echo "已建立本機 .env（隨機 JWT_SECRET，展示模式）。"
fi

docker compose -f compose.ocr.yaml --env-file .env up --build -d
for _ in $(seq 1 90); do
  if curl -fsS http://127.0.0.1:8100/health/ready >/dev/null 2>&1; then
    echo "後端就緒：http://127.0.0.1:8100（API 文件 /docs）"
    echo "前端：http://localhost:5174"
    exit 0
  fi
  sleep 2
done
echo "後端未在時限內就緒，請執行：docker compose -f compose.ocr.yaml logs backend setup" >&2
exit 1
