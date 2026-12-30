# The dashboard's image (ADR 0072): Node builds dist/ as `task dashboard:build` does (the
# type check, then Vite), and nginx serves it as its ordinary user, forwarding /api to
# platform-api (nginx.conf).
# Built from the repo root: docker build -f dashboard/Dockerfile .

FROM node:24.24.0-alpine AS build
WORKDIR /src
# The npm workspace: its lockfile, and the package.json of the dashboard and of the
# message contracts, whose types it imports.
COPY package.json package-lock.json ./
COPY contracts/package.json contracts/
COPY dashboard/package.json dashboard/
# The dashboard's packages and the root's tools (TypeScript); no install scripts run.
RUN --mount=type=cache,target=/root/.npm \
    npm ci --workspace dashboard --include-workspace-root \
        --ignore-scripts --no-audit --no-fund
COPY contracts/ts contracts/ts
COPY dashboard dashboard
RUN npm run build --workspace dashboard

FROM nginx:1.30.9-alpine
# What Alpine has fixed since this base image was built (ADR 0084). Not nginx itself: Alpine
# has a package of that name too, which would replace the one nginx's own image comes with.
RUN apk upgrade --no-cache --ignore $(apk info --quiet | grep '^nginx')
# The image's own site and pages go; nginx.conf replaces its main configuration.
RUN rm /etc/nginx/conf.d/default.conf /usr/share/nginx/html/*
COPY dashboard/nginx.conf /etc/nginx/nginx.conf
# Filled in when the container starts, with API_URL, TRUSTED_PROXY, ADMIN_SIGN_IN and the
# container's own DNS server.
COPY dashboard/api.conf.template /etc/nginx/templates/
ENV NGINX_ENVSUBST_OUTPUT_DIR=/tmp \
    NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1 \
    TRUSTED_PROXY=unix: \
    ADMIN_SIGN_IN=on
COPY --from=build /src/dashboard/dist /usr/share/nginx/html
# nginx, the image's ordinary user, by its number: Kubernetes cannot tell from a name that it is not root.
# It listens on 8080 (the base image's EXPOSE 80 stays, unused: nothing listens there).
USER 101
EXPOSE 8080
