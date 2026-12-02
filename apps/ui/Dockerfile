# Studio static image. Build from the repo root:
#   docker build -f apps/ui/Dockerfile -t dms-studio .
#
# The final process is nginxinc/nginx-unprivileged. It listens on 8080 and
# runs as the nginx user (uid 101), not root:
#   docker run -p 8080:8080 -e DMS_API_BASE=/api dms-studio
#
# Env files are not copied into either stage. DMS_API_BASE is read when the
# container starts and written to env.js. The healthcheck requests / and
# looks for the app shell marker. It does not call the API.

FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a AS build

WORKDIR /src/apps/ui
COPY apps/ui/package.json apps/ui/package-lock.json ./
# The browsers are not needed to compile the SPA.
ENV PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
RUN npm ci
COPY apps/ui/index.html apps/ui/tsconfig.json apps/ui/vite.config.ts ./
COPY apps/ui/src ./src
COPY apps/ui/public ./public
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine@sha256:65e3e85dbaed8ba248841d9d58a899b6197106c23cb0ff1a132b7bfe0547e4c0

COPY apps/ui/nginx.conf /etc/nginx/conf.d/default.conf
COPY apps/ui/nginx-security-headers.conf /etc/nginx/security-headers.conf
COPY apps/ui/docker-entrypoint.d/40-write-env.sh /docker-entrypoint.d/40-write-env.sh
COPY --from=build /src/apps/ui/dist /usr/share/nginx/html

USER root
RUN chmod 755 /docker-entrypoint.d/40-write-env.sh \
    && chown nginx:nginx /usr/share/nginx/html/env.js \
    && chmod 644 /usr/share/nginx/html/env.js
USER nginx

EXPOSE 8080

# Confirms nginx is serving the shell. Does not call /health, /v1/ready, or
# any other backend route.
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD /bin/busybox wget -q -O - http://127.0.0.1:8080/ | /bin/busybox grep -q 'name="dms-shell"'
