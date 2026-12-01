# Xenix Consumer Backend

The consumer desktop stores workspaces on the device. This service owns accounts, hashed sessions and the credit ledger in PostgreSQL. It exposes the hosted chat and embedding gateway used by the desktop. Only the backend receives upstream model and Stripe keys.

## Develop locally

Run these commands in this directory with Node 22.12 or newer, pnpm 10.28.1 and a development PostgreSQL instance.

```sh
docker run --name xenix-consumer-db -d -e POSTGRES_USER=xenix -e POSTGRES_PASSWORD=xenix-dev-only -e POSTGRES_DB=xenix_consumer -p 127.0.0.1:55482:5432 postgres:17-alpine
cp .env.example .env
pnpm install --frozen-lockfile
pnpm build
pnpm db:migrate
pnpm dev
```

The API listens on `127.0.0.1:8788` by default. `GET /healthz` checks that the migrated database is reachable. `pnpm check` checks types and migrations. `pnpm test` uses a disposable migrated PostgreSQL database named by `DATABASE_URL` and a test upstream. The desktop uses the same service through `pdm run consumer` from the repository root.

Set `MODEL_API_URL` to an OpenAI-compatible API base including `/v1`, along with the upstream key and model. Set the optional embedding model and dimensions together. The gateway charges one credit per upstream request, including embeddings. A rejection before the upstream starts returning a successful response restores the reserved credit. The signup grant defaults to 20 credits. A non-loopback backend requires an invitation code.

## Configure billing

Supply both Stripe Price IDs, the API key, the webhook signing secret and the return URL. Set the amount of credits to grant per purchase or subscription cycle. Configure the Stripe customer portal for subscription management. Start with Stripe test mode.

Send `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `invoice.paid`, `customer.subscription.updated` and `customer.subscription.deleted` to `/v1/billing/webhook`. Credits for confirmed purchases and subscription cycles are applied once per Checkout Session or invoice. The desktop refreshes the account balance after checkout. Keep the configured price mapping stable while those prices can still produce webhook deliveries.

## Run the built service

`pnpm build` builds the Vite server and migration entry points. Apply `pnpm db:migrate` before `pnpm start`. Build the image from this directory with `docker build -t xenix-consumer-backend:local .` or download a candidate from a manual run of Consumer Backend CI. Run `node dist/migrate.js` as a release job before starting new service replicas. Put the deployed service behind HTTPS and supply the database URL, gateway configuration and invitation code from deployment secrets.
