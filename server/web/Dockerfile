# web = Caddy serving the PWA (site 1) and the ingest split (site 2). Build context: repo root.
# Stage 1 builds the SvelteKit SPA from the lockfile; stage 2 is Caddy with the static build in /srv.
FROM node:22.24.0-bookworm-slim AS build
WORKDIR /web
COPY server/web/package.json server/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY server/web/ ./
COPY VERSION /VERSION
RUN MTF_VERSION="$(cat /VERSION)" npm run build

FROM caddy:2.11.9-alpine
COPY server/web/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /web/build /srv
EXPOSE 8080 8081
