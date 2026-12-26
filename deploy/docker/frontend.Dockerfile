# 前端镜像由 node 构建，nginx 提供静态资源并将 API 和 WebSocket 转发给 app。
# 构建：docker build -f deploy/docker/frontend.Dockerfile .（上下文 = 仓库根）
FROM node:20-alpine AS build
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM nginx:1.27-alpine
COPY deploy/nginx/nginx.container.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
