import { observeHttp } from './instrumentation'
import { admission, settlement, type LedgerService } from './ledger-service'
import { Hono } from 'hono'
import { bodyLimit } from 'hono/body-limit'
import { z } from 'zod'
import { requestFailures, type Env } from './http'
import type { TraceConfig } from './traces'
import { requestId } from '../contract'
import { matchesSecret } from './accounts'

// The gateway authenticates the JWT. Wallet mutations still lock the account and
// guard against a revoked session racing the debit. No user bearer crosses this boundary.
export function privateLedgerRoutes(ledger: LedgerService, secret: string, config: TraceConfig) {
  const app = new Hono<Env>()
  app.use('*', observeHttp('ledger'))
  app.use('*', requestFailures(config, 'ledger.http'))
  app.onError((_, c) => c.json({ error: 'service_unavailable' }, 503))
  app.use('*', bodyLimit({ maxSize: 4096 }))
  app.use('*', async (c, next) => {
    if (!matchesSecret(secret, c.req.header('X-Xenix-Service') ?? '')) return c.body(null, 403)
    c.header('Cache-Control', 'no-store')
    await next()
  })
  app.post('/reserve', async c => {
    const input = admission.safeParse(await c.req.json())
    if (!input.success) {
      c.error = input.error
      c.set('rejection', { id: requestId.safeParse(c.req.header('X-Request-ID')).data ?? crypto.randomUUID(), code: 'invalid_request' })
      return c.json({ error: 'invalid_request' })
    }
    return c.json(await ledger.admit(input.data))
  })
  // Bind the provider handshake to the reservation before accepting the first byte of speech.
  app.post('/provider-receipt', async c => {
    const { id, owner, reference } = z.strictObject({
      id: z.uuid(), owner: z.uuid(), reference: z.string().regex(/^[A-Za-z0-9_-]{8,128}$/),
    }).parse(await c.req.json())
    return c.body(null, await ledger.bindReceipt(id, owner, reference) ? 204 : 409)
  })
  app.post('/settle', async c => {
    const parsed = settlement.safeParse(await c.req.json())
    if (!parsed.success) { c.error = parsed.error; return c.body(null, 400) }
    const result = await ledger.settle(parsed.data)
    if (result === 'missing') return c.body(null, 404)
    if (result === 'invalid') return c.body(null, 400)
    if (result === 'conflict') return c.body(null, 409)
    return c.json(result)
  })
  app.post('/status', async c => {
    const { requestId: id, accountId } = z.strictObject({ requestId, accountId: z.uuid() }).parse(await c.req.json())
    const row = await ledger.status(accountId, id)
    return row ? c.json(row) : c.body(null, 404)
  })
  return app
}
