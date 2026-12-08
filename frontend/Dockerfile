# syntax=docker/dockerfile:1.7

# Stage 1: build the SPA.
FROM --platform=$BUILDPLATFORM node:22-alpine AS builder
WORKDIR /app

ARG VITE_APP_VERSION=dev
ENV VITE_APP_VERSION=${VITE_APP_VERSION}

# CE release fallback edition. Edition is normally decided at runtime by the
# backend (GET /api/v1/config); VITE_EDITION only takes effect when that fetch
# fails, so baking =ce makes this CE image fail safe to CE (no EE login wall)
# instead of the EE default. See src/lib/runtime-config.ts fallbackRuntimeConfig().
ARG VITE_EDITION=ce
ENV VITE_EDITION=${VITE_EDITION}

ARG VITE_PIKO_ASSET_BASE
ENV VITE_PIKO_ASSET_BASE=${VITE_PIKO_ASSET_BASE}

# Use pnpm (matches local dev) instead of npm — a single lockfile as source of
# truth, which removes the npm/pnpm dual-lockfile drift that made `npm ci` fail.
# corepack picks the version pinned in package.json's "packageManager" field.
# pnpm-workspace.yaml is required here: it carries the allowBuilds approvals that
# keep `pnpm install` from erroring on skipped (unneeded) dependency build scripts.
RUN corepack enable
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

COPY . .
RUN pnpm build \
    && node --input-type=module -e 'import { writeFileSync } from "node:fs"; import { resolvePikoAssetBase } from "./piko-assets.config.mjs"; writeFileSync("/app/piko-asset-origin", new URL(resolvePikoAssetBase(process.env.VITE_PIKO_ASSET_BASE)).origin)'

# Parse the rendered runtime template in CI without building the SPA image.
FROM nginx:1.27-alpine AS nginx-config-test
ENV BACKEND_HOST=127.0.0.1 \
    BACKEND_PORT=8780 \
    CSP_PAYMENT_FORM_ORIGINS="" \
    CSP_OPENFILM_PREVIEW_ORIGIN="" \
    NGINX_ENVSUBST_FILTER="^(BACKEND_HOST|BACKEND_PORT|CSP_PAYMENT_FORM_ORIGINS|CSP_OPENFILM_PREVIEW_ORIGIN|CSP_PIKO_ASSET_ORIGIN)$"
COPY --chmod=755 docker/18-piko-asset-csp.envsh /docker-entrypoint.d/18-piko-asset-csp.envsh
COPY --chmod=755 docker/19-payment-form-csp.envsh /docker-entrypoint.d/19-payment-form-csp.envsh
COPY --chmod=755 docker/20-openfilm-preview.envsh /docker-entrypoint.d/20-openfilm-preview.envsh
COPY docker/nginx.conf.template /etc/nginx/templates/default.conf.template
RUN /docker-entrypoint.sh nginx -t \
    && CSP_PAYMENT_FORM_ORIGINS="https://pay.example.test" /docker-entrypoint.sh nginx -t \
    && CSP_OPENFILM_PREVIEW_ORIGIN="https://preview.example.test" /docker-entrypoint.sh nginx -t \
    && printf 'https://piko-mirror.example.test:8443' > /etc/nginx/piko-asset-origin \
    && /docker-entrypoint.sh nginx -t \
    && grep -q 'https://piko-mirror.example.test:8443' /etc/nginx/conf.d/default.conf

# Stage 2: serve via nginx + reverse-proxy /api /static to the backend Service.
FROM nginx:1.27-alpine AS runtime

# Defaults overridable per environment via Helm values -> Deployment env.
ENV BACKEND_HOST=novelvideo-ui-staging \
    BACKEND_PORT=8780 \
    CSP_PAYMENT_FORM_ORIGINS="" \
    CSP_OPENFILM_PREVIEW_ORIGIN="" \
    NGINX_ENVSUBST_FILTER="^(BACKEND_HOST|BACKEND_PORT|CSP_PAYMENT_FORM_ORIGINS|CSP_OPENFILM_PREVIEW_ORIGIN|CSP_PIKO_ASSET_ORIGIN)$"

COPY --from=builder /app/dist /usr/share/nginx/html
COPY --from=builder /app/piko-asset-origin /etc/nginx/piko-asset-origin
COPY --chmod=755 docker/18-piko-asset-csp.envsh /docker-entrypoint.d/18-piko-asset-csp.envsh
COPY --chmod=755 docker/19-payment-form-csp.envsh /docker-entrypoint.d/19-payment-form-csp.envsh
COPY --chmod=755 docker/20-openfilm-preview.envsh /docker-entrypoint.d/20-openfilm-preview.envsh
COPY docker/nginx.conf.template /etc/nginx/templates/default.conf.template

EXPOSE 80
