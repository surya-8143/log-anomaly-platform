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

# The packages it runs with.
FROM node:24.24.0-alpine AS packages
WORKDIR /app
COPY package.json package-lock.json ./
COPY services/shop-storefront/package.json services/shop-storefront/
COPY loadtest/package.json loadtest/
RUN --mount=type=cache,target=/root/.npm \
    npm ci --workspace shop-storefront --omit=dev \
        --ignore-scripts --no-audit --no-fund

FROM node:24.24.0-alpine
# What Alpine has fixed since this base image was built (ADR 0084), and no package manager:
# only node runs here, and npm's own packages have vulnerabilities too.
RUN apk upgrade --no-cache \
    && rm -r /usr/local/lib/node_modules /opt/yarn-* \
        /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack \
        /usr/local/bin/yarn /usr/local/bin/yarnpkg
ENV NODE_ENV=production
WORKDIR /app
COPY --from=packages /app ./
COPY --from=build /src/services/shop-storefront/dist services/shop-storefront/dist
# node, the image's ordinary user, by its number: Kubernetes cannot tell from a name that it is not root.
USER 1000
WORKDIR /app/services/shop-storefront
EXPOSE 8100
CMD ["node", "dist/server.js"]
