# Build:  docker build -t uptime-agent agent/
# Run:    docker run -d --name uptime-agent --restart unless-stopped \
#           --network host --env-file /etc/uptime-agent.env uptime-agent
# (--network host lets the container use the host's Tailscale connection and MagicDNS.)
FROM golang:1.24.7-alpine AS build
WORKDIR /src
COPY go.mod ./
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/uptime-agent ./cmd/uptime-agent

# Distroless: no shell or package manager, just the binary and CA certificates.
FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /out/uptime-agent /uptime-agent
USER nonroot:nonroot
ENTRYPOINT ["/uptime-agent"]
