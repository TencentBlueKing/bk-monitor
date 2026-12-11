ARG NODE_IMAGE=node:24.22.2-bookworm-slim

FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS nodejs

WORKDIR /app/webpack
COPY package.json .
RUN npm install -g "$(node -p "require('./package.json').packageManager")" && pnpm --version

COPY . .

RUN pnpm install --frozen-lockfile
# 单个嵌入包构建需要超过 2 GiB 的 Node 堆。小型构建器串行运行六个应用。
ARG BUILD_CONCURRENCY=1
RUN NODE_OPTIONS=--max-old-space-size=4096 PNPM_CONFIG_WORKSPACE_CONCURRENCY=${BUILD_CONCURRENCY} pnpm run build
RUN tar -czf /frontend.tar.gz monitor fta weixin apm trace external

FROM busybox:1.37.0 AS archive
COPY --from=nodejs /frontend.tar.gz /code/frontend.tar.gz
CMD [ "echo", "前端构建完毕" ]
