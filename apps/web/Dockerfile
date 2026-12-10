# Staging image for the web app: the built SPA behind nginx, which also
# forwards /api/ to core-api on the private network so the browser keeps one
# origin (session and CSRF cookies stay same-site). Build from the repo root:
#   docker build -f apps/web/Dockerfile -t ledgerlens-web .
FROM node:22-slim AS build
WORKDIR /repo
RUN npm install --global pnpm@10.12.1
COPY package.json pnpm-workspace.yaml ./
COPY apps/web/package.json apps/web/
# No lockfile is committed yet (same as CI); switch to --frozen-lockfile once it is.
RUN pnpm install --no-frozen-lockfile --filter @ledgerlens/web
COPY apps/web apps/web
RUN pnpm --filter @ledgerlens/web build

FROM nginxinc/nginx-unprivileged:1.27-alpine
# Rendered by the image's entrypoint (envsubst) from PORT and CORE_API_URL.
COPY apps/web/deploy/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /repo/apps/web/dist /usr/share/nginx/html
ENV PORT=8080
EXPOSE 8080
