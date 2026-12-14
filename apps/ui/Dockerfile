FROM node:22-slim AS base

WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1

FROM base AS notices
COPY LICENSE NOTICE.md THIRD_PARTY_NOTICES.md /usr/share/doc/wotbot/
COPY licenses/ /usr/share/doc/wotbot/licenses/

FROM notices AS dev

ARG APP_VERSION=""
COPY scripts/package-notices.mjs /scripts/
COPY apps/ui/ ./
ENV WOTBOT_DOCS_DIR=/usr/share/doc/wotbot
ENV APP_VERSION=$APP_VERSION
ENV NEXT_PUBLIC_APP_VERSION=$APP_VERSION

CMD ["sh", "./scripts/dev-entrypoint.sh"]

FROM base AS deps

COPY apps/ui/package.json apps/ui/package-lock.json ./
RUN npm ci

FROM deps AS build

ARG APP_VERSION=""
ENV WOTBOT_DOCS_DIR=/usr/share/doc/wotbot
ENV NEXT_PUBLIC_APP_VERSION=$APP_VERSION

COPY --from=notices /usr/share/doc/wotbot/ /usr/share/doc/wotbot/
COPY scripts/package-notices.mjs /scripts/
COPY apps/ui/ ./
RUN npm run build

FROM notices AS runtime

ARG APP_VERSION=""
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
COPY --from=build /app/public ./public

ENV APP_VERSION=$APP_VERSION
ENV NEXT_PUBLIC_APP_VERSION=$APP_VERSION
ENV HOSTNAME=0.0.0.0
ENV PORT=3000

EXPOSE 3000

CMD ["node", "server.js"]
