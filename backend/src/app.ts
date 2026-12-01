import { randomUUID } from 'node:crypto'
import { eq, inArray, sql } from 'drizzle-orm'
import { Hono } from 'hono'
import { bodyLimit } from 'hono/body-limit'
import { z } from 'zod'
import {
  AuthBusy, credentials, digest, grantCredits, hashPassword, issueSession, matchesSecret,
  reserveCredit, sessionAccount, verifyPassword, type Account,
} from './accounts'
import { BillingUnavailable, InvalidWebhook, checkoutKind, createBilling } from './billing'
import type { Config } from './config'
import type { Database } from './db'
import { accounts, sessions, subscriptions } from './schema'

const chatRequest = z.object({
  model: z.literal('chat'),
  messages: z.array(z.record(z.string(), z.unknown())).min(1).max(1024),
  tools: z.array(z.record(z.string(), z.unknown())).max(128).optional(),
  tool_choice: z.literal('auto').optional(),
  stream: z.boolean().optional(),
  stream_options: z.object({ include_usage: z.boolean() }).optional(),
  temperature: z.number().min(0).max(2).optional(),
})
const embeddingRequest = z.object({
  model: z.literal('embedding'),
  input: z.union([z.string().max(100_000), z.array(z.string().max(100_000)).min(1).max(128)]),
})
const error = (message: string) => ({ error: { message } })

export function createApp(db: Database, config: Config) {
  const app = new Hono<{ Variables: { account: Account } }>()
  const billing = createBilling(db, config)
  app.use('*', bodyLimit({ maxSize: 4 * 1024 * 1024, onError: (c) => c.json(error('Request too large'), 413) }))
  app.use('/v1/*', async (c, next) => {
    c.header('Cache-Control', 'no-store')
    await next()
  })
  app.onError((err, c) => {
    if (err instanceof AuthBusy) return c.json(error('Try again shortly'), 429)
    if (err instanceof InvalidWebhook) return c.json(error('Invalid webhook signature'), 400)
    if (err instanceof BillingUnavailable) return c.json(error('Checkout unavailable'), 502)
    console.error('Consumer API failed', c.req.method, c.req.path, err.name)
    return c.json(error('Service unavailable'), 503)
  })
  app.get('/healthz', async (c) => {
    await db.select({ migrated: sql`1` }).from(accounts).limit(1)
    return c.json({ status: 'ok' })
  })
  app.post('/v1/auth/register', async (c) => {
    const input = credentials.safeParse(await c.req.json().catch(() => undefined))
    if (!input.success) return c.json(error('Enter a valid email and a password of at least 12 characters'), 400)
    const { email, password, inviteCode } = input.data
    if (config.SIGNUP_INVITE_CODE && !matchesSecret(config.SIGNUP_INVITE_CODE, inviteCode ?? '')) {
      return c.json(error('A valid invitation code is required'), 403)
    }
    const passwordHash = await hashPassword(password)
    const session = await db.transaction(async (tx) => {
      const [account] = await tx.insert(accounts).values({ email, passwordHash })
        .onConflictDoNothing().returning({ id: accounts.id })
      if (!account) return
      await grantCredits(tx, account.id, config.FREE_CREDITS, `signup:${account.id}`, 'signup')
      return issueSession(tx, account.id)
    })
    return session ? c.json(session, 201) : c.json(error('An account already uses this email'), 409)
  })
  app.post('/v1/auth/login', async (c) => {
    const input = credentials.safeParse(await c.req.json().catch(() => undefined))
    if (!input.success) return c.json(error('Invalid email or password'), 401)
    const [account] = await db.select().from(accounts).where(eq(accounts.email, input.data.email))
    if (!await verifyPassword(input.data.password, account?.passwordHash) || !account) {
      return c.json(error('Invalid email or password'), 401)
    }
    return c.json(await issueSession(db, account.id))
  })
  app.post('/v1/billing/webhook', async (c) => {
    if (!billing) return c.json(error('Billing is disabled'), 503)
    await billing.webhook(await c.req.text(), c.req.header('stripe-signature') ?? '')
    return c.json({ received: true })
  })

  const authenticated = new Hono<{ Variables: { account: Account } }>()
  authenticated.use('*', async (c, next) => {
    const account = await sessionAccount(db, c.req.header('Authorization'))
    if (!account) return c.json(error('Sign in to continue'), 401)
    c.set('account', account)
    await next()
  })
  authenticated.delete('/auth/session', async (c) => {
    await db.delete(sessions).where(eq(sessions.digest, c.get('account').tokenDigest))
    return c.body(null, 204)
  })
  authenticated.get('/me', async (c) => {
    const { id, email, credits } = c.get('account')
    const [activeSubscription] = await db.select({ status: subscriptions.status }).from(subscriptions)
      .where(sql`${subscriptions.accountId} = ${id} AND ${inArray(subscriptions.status, ['active', 'trialing'])}`).limit(1)
    const [customer] = await db.select({ id: subscriptions.id }).from(subscriptions)
      .where(eq(subscriptions.accountId, id)).limit(1)
    return c.json({
      id, email, credits, subscription: activeSubscription?.status ?? null, billing: Boolean(billing),
      billingPortal: Boolean(billing && customer), chat: Boolean(config.CHAT_MODEL),
      embeddingDimensions: config.EMBEDDING_MODEL ? config.EMBEDDING_DIMENSIONS : null,
      embeddingProfile: config.EMBEDDING_MODEL
        ? digest(JSON.stringify([config.MODEL_API_URL, config.EMBEDDING_MODEL, config.EMBEDDING_DIMENSIONS])).slice(0, 16)
        : null,
    })
  })
  authenticated.post('/billing/checkout', async (c) => {
    if (!billing) return c.json(error('Billing is disabled'), 503)
    const input = z.object({ kind: checkoutKind }).safeParse(await c.req.json().catch(() => undefined))
    if (!input.success) return c.json(error('Select a checkout option'), 400)
    return c.json({ url: await billing.checkout(c.get('account'), input.data.kind) })
  })
  authenticated.post('/billing/portal', async (c) => {
    const url = await billing?.portal(c.get('account').id)
    return url ? c.json({ url }) : c.json(error('No billing profile'), 404)
  })

  async function forward(account: Account, path: string, model: string, request: object, signal: AbortSignal) {
    const reference = `model:${randomUUID()}`
    if (!await reserveCredit(db, account.id, reference)) {
      return Response.json(error('Insufficient credits'), { status: 402 })
    }
    let response: Response | undefined
    try {
      response = await fetch(`${config.MODEL_API_URL!.replace(/\/+$/, '')}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${config.MODEL_API_KEY}` },
        body: JSON.stringify({ ...request, model }),
        redirect: 'error',
        signal: AbortSignal.any([signal, AbortSignal.timeout(120_000)]),
      })
    } catch (err) {
      console.error('Model request failed', err instanceof Error ? err.name : 'unknown')
    }
    if (!response?.ok || !response.body) {
      await response?.body?.cancel().catch(() => undefined)
      await db.transaction((tx) => grantCredits(tx, account.id, 1, `refund:${reference}`, 'model_failed'))
      return Response.json(error('Model service unavailable'), { status: 502 })
    }
    return new Response(response.body, {
      headers: { 'Content-Type': response.headers.get('Content-Type') ?? 'application/json', 'Cache-Control': 'no-store' },
    })
  }

  authenticated.post('/chat/completions', async (c) => {
    if (!config.CHAT_MODEL) return c.json(error('Chat is not configured'), 503)
    const input = chatRequest.safeParse(await c.req.json().catch(() => undefined))
    if (!input.success) return c.json(error('Invalid chat request'), 400)
    return forward(c.get('account'), '/chat/completions', config.CHAT_MODEL, input.data, c.req.raw.signal)
  })
  authenticated.post('/embeddings', async (c) => {
    if (!config.EMBEDDING_MODEL) return c.json(error('Embeddings are not configured'), 503)
    const input = embeddingRequest.safeParse(await c.req.json().catch(() => undefined))
    if (!input.success) return c.json(error('Invalid embedding request'), 400)
    return forward(c.get('account'), '/embeddings', config.EMBEDDING_MODEL, input.data, c.req.raw.signal)
  })
  app.route('/v1', authenticated)
  return app
}
