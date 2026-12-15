# shop-payments' image (ADR 0020): the Go program alone on an empty image.
# Built from the repo root: docker build -f services/shop-payments/Dockerfile .

FROM golang:1.27 AS build
# The Go in the image (1.27.5) is new enough for go.mod: never download another.
ENV GOTOOLCHAIN=local CGO_ENABLED=0
WORKDIR /src
COPY services/shop-payments/go.mod services/shop-payments/go.sum ./
COPY services/shop-payments/*.go ./
# Modules and compiled packages stay in Docker's build cache between builds.
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    go build -trimpath -ldflags="-s -w" -o /out/shop-payments .

# An empty image: no shell, no package manager, nothing to attack but the program.
# The health check is the program itself: `shop-payments healthcheck`.
FROM scratch
COPY --from=build /out/shop-payments /shop-payments
# An ordinary user (nobody), not root.
USER 65534:65534
EXPOSE 8102
ENTRYPOINT ["/shop-payments"]
