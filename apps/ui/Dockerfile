# Studio static image. Build from the repo root:
#   docker build -f apps/ui/Dockerfile -t dms-studio .
#
# Listens on 8080. The process is uid/gid 1200 (APP_UID / APP_GID), not root.
# DMS_API_BASE is read when the container starts and written to env.js only.
# The nginx config stays root-owned. The healthcheck requests / and looks for
# the app shell marker. It does not call the API.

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

# NAS volumes are owned by 1200. Override only when the host user is different.
ARG APP_UID=1200
ARG APP_GID=1200

COPY apps/ui/nginx.conf /etc/nginx/conf.d/default.conf
COPY apps/ui/nginx-security-headers.conf /etc/nginx/security-headers.conf
COPY apps/ui/docker-entrypoint.d/40-write-env.sh /docker-entrypoint.d/40-write-env.sh
COPY --from=build /src/apps/ui/dist /usr/share/nginx/html
COPY apps/ui/docker-entrypoint.sh /usr/local/bin/dms-entrypoint.sh

USER root
# env.js is the one file the process may rewrite: the entrypoint writes the
# public API prefix there. The nginx config and the rest of the tree stay root.
RUN addgroup -g ${APP_GID} -S dms \
    && adduser -u ${APP_UID} -S -D -H -G dms dms \
    && mkdir -p /var/cache/nginx /var/run \
        /tmp/proxy_temp /tmp/client_temp /tmp/fastcgi_temp /tmp/uwsgi_temp /tmp/scgi_temp \
    && chown ${APP_UID}:${APP_GID} /usr/share/nginx/html/env.js /var/cache/nginx /var/run \
        /tmp/proxy_temp /tmp/client_temp /tmp/fastcgi_temp /tmp/uwsgi_temp /tmp/scgi_temp \
    && chmod 755 /docker-entrypoint.d/40-write-env.sh /usr/local/bin/dms-entrypoint.sh \
    && chmod 644 /usr/share/nginx/html/env.js /etc/nginx/conf.d/default.conf \
    && find /etc/nginx -perm /022 -exec chmod go-w {} +

USER ${APP_UID}:${APP_GID}
EXPOSE 8080

# Confirms nginx is serving the shell. Does not call /health, /v1/ready, or
# any other backend route.
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD /bin/busybox wget -q -O - http://127.0.0.1:8080/ | /bin/busybox grep -q 'name="dms-shell"'
ENTRYPOINT ["/usr/local/bin/dms-entrypoint.sh"]
