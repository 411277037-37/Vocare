# VoCare Frontend (Next.js 16 + vinext + Vite 8 on Node 22)
# Builds and validates the production artifact, then serves SSR/assets via vinext start.

FROM node:22-bookworm-slim

ENV NODE_ENV=production \
    PORT=3000 \
    WRANGLER_SEND_METRICS=false \
    WRANGLER_WRITE_LOGS=false \
    WRANGLER_LOG_PATH=/tmp/wrangler.log

WORKDIR /app

COPY package.json package-lock.json .npmrc ./
RUN npm ci

COPY . .

ARG VITE_API_BASE_URL
ARG VITE_CAREBOT_API_BASE_URL=""

RUN test -n "${VITE_API_BASE_URL}" || (echo "Build arg VITE_API_BASE_URL is required (e.g. https://api.example.tw/api/v1)" >&2; exit 1) \
    && VITE_API_BASE_URL="${VITE_API_BASE_URL}" \
       VITE_CAREBOT_API_BASE_URL="${VITE_CAREBOT_API_BASE_URL}" \
       npm run build \
    && rm -rf .sites-runtime .wrangler \
    && chown -R node:node /app

USER node
EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:3000').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"

CMD ["./node_modules/.bin/vinext", "start", "--hostname", "0.0.0.0", "--port", "3000"]

