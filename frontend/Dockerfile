# syntax=docker/dockerfile:1
# Build context: repository root (so docker/certs is reachable).
FROM node:22.23.5-bookworm-slim AS deps
# Optional extra CA certificates (docker/certs/*.crt) for TLS-intercepting proxies.
COPY docker/certs/ /tmp/certs/
RUN cat /tmp/certs/*.crt > /usr/local/share/extra-ca.pem 2>/dev/null || true
ENV NODE_EXTRA_CA_CERTS=/usr/local/share/extra-ca.pem
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./

# `make test`: type-check + Vitest with coverage thresholds.
FROM deps AS test
CMD ["sh", "-c", "npm run typecheck && npm test"]

FROM deps AS build
RUN npm run build

FROM nginx:1.29-alpine AS web
COPY frontend/docker/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /web/dist /usr/share/nginx/html
ENV API_UPSTREAM=http://api:8000
EXPOSE 80

# `make e2e`: Playwright runner (browsers ship with the image; version matches @playwright/test).
FROM mcr.microsoft.com/playwright:v1.63.0-noble AS e2e
# Optional extra CA certificates (docker/certs/*.crt) for TLS-intercepting proxies.
COPY docker/certs/ /tmp/certs/
RUN cat /tmp/certs/*.crt > /usr/local/share/extra-ca.pem 2>/dev/null || true
ENV NODE_EXTRA_CA_CERTS=/usr/local/share/extra-ca.pem
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
CMD ["npx", "playwright", "test", "--trace", "off"]
