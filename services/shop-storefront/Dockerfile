# shop-storefront's image (ADR 0020): Node 24 running the compiled JavaScript in dist/,
# with the runtime packages only.
# Built from the repo root: docker build -f services/shop-storefront/Dockerfile .

FROM node:24.24.0-alpine AS build
WORKDIR /src
# The npm workspace: its lockfile and every member's package.json, so npm can read it.
COPY package.json package-lock.json ./
COPY services/shop-storefront/package.json services/shop-storefront/
COPY loadtest/package.json loadtest/
# The storefront's packages and the root's tools (TypeScript); no install scripts run.
RUN --mount=type=cache,target=/root/.npm \
    npm ci --workspace shop-storefront --include-workspace-root \
        --ignore-scripts --no-audit --no-fund
COPY services/shop-storefront services/shop-storefront
RUN npm run build --workspace shop-storefront

FROM node:24.24.0-alpine
ENV NODE_ENV=production
WORKDIR /app
COPY package.json package-lock.json ./
COPY services/shop-storefront/package.json services/shop-storefront/
COPY loadtest/package.json loadtest/
RUN --mount=type=cache,target=/root/.npm \
    npm ci --workspace shop-storefront --omit=dev \
        --ignore-scripts --no-audit --no-fund
COPY --from=build /src/services/shop-storefront/dist services/shop-storefront/dist
# The image's ordinary user, not root.
USER node
WORKDIR /app/services/shop-storefront
EXPOSE 8100
CMD ["node", "dist/server.js"]
