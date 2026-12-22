FROM node:22.22.3-bookworm-slim AS build
WORKDIR /app
RUN npm install --global pnpm@10.28.1
COPY package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY vite.config.ts tsconfig.json ./
COPY src ./src
COPY contract ./contract
RUN pnpm build && pnpm prune --prod

FROM node:22.22.3-bookworm-slim
WORKDIR /app
ENV NODE_ENV=production HOST=0.0.0.0
COPY --from=build /app/package.json /app/package.json
COPY --from=build /app/node_modules /app/node_modules
COPY --from=build /app/dist /app/dist
COPY drizzle /app/drizzle
USER node
EXPOSE 8788
CMD ["node", "dist/server.js"]
