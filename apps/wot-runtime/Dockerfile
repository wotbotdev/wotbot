FROM node:22-bookworm AS deps

WORKDIR /app
COPY apps/wot-runtime/package*.json ./
RUN npm ci

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY LICENSE NOTICE.md THIRD_PARTY_NOTICES.md /usr/share/doc/wotbot/
COPY licenses/ /usr/share/doc/wotbot/licenses/

FROM deps AS builder

COPY apps/wot-runtime/tsconfig.json ./
COPY apps/wot-runtime/src ./src
RUN npm run build
RUN npm prune --omit=dev
COPY scripts/package-notices.mjs /scripts/
RUN node /scripts/package-notices.mjs /usr/share/doc/wotbot

FROM node:22-slim AS production

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=builder /app/package*.json ./
COPY --from=builder /app/node_modules ./node_modules
COPY --from=builder /app/dist ./dist

COPY --from=builder /usr/share/doc/wotbot/ /usr/share/doc/wotbot/

ENV REGISTRY_URL=http://wotbot:8123 \
    REDIS_URL=redis://valkey:6379 \
    WOT_RUNTIME_STREAM=wot_runtime_events

EXPOSE 3003
CMD ["node", "dist/index.js"]
