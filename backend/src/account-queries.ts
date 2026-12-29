import { readFile } from 'node:fs/promises'
import { and, desc, eq, isNotNull, lt, or } from 'drizzle-orm'
import { Hono } from 'hono'
import { z } from 'zod'
import { pageQuery, type entriesResponse, meResponse, type usageResponse, type walletResponse } from '../contract'
import { verifiedEmail } from './accounts'
import { planSummary } from './commerce'
import type { Config } from './config'
import type { Database } from './db'
import { requestSummary } from './request-store'
import { issueGatewayAccess } from './gateway-identity'
import { fail, type Env } from './http'
import { aiRequests, creditLots, ledger, subscriptions } from './schema'
import type { Clock } from './clock'
import { currentRate, walletBalance } from './wallet'

const cursorId = z.uuid()
const cursorDate = z.iso.datetime({ precision: 3 })
const ledgerCursor = z.string().regex(/^[1-9]\d{0,18}$/).refine((value) => BigInt(value) <= 9_223_372_036_854_775_807n)
const encodeCursor = (cursor: string) => Buffer.from(cursor).toString('base64url')
function decodeCursor(cursor: string) {
  const value = Buffer.from(cursor, 'base64url').toString()
  return encodeCursor(value) === cursor ? value : ''
}

type ModelAvailability = Pick<Config,
  'LEDGER_SERVICE_SECRET' | 'GATEWAY_SIGNING_KEY' | 'GATEWAY_CATALOG_FILE' | 'AUTH_PUBLIC_ORIGIN' |
  'CHAT_MODEL' | 'CHAT_CONTEXT_WINDOW' | 'EMBEDDING_MODEL' | 'EMBEDDING_DIMENSIONS' | 'EMBEDDING_PROFILE'>

function usagePosition(cursor?: string) {
  if (cursor === undefined) return undefined
  const [date, id, extra] = decodeCursor(cursor).split('~')
  const before = cursorDate.safeParse(date)
  const last = cursorId.safeParse(id)
  if (!before.success || !last.success || extra !== undefined) return null
  return { at: new Date(before.data), id: last.data }
}

/** 仅挂在已认证路由下。账号来自会话，流水按账本编号、用量按完成时间和请求编号翻页。 */
export function accountQueries(db: Database, config: ModelAvailability, clock: Clock, billingEnabled: boolean) {
  const routes = new Hono<Env>()
  profileRoute(routes, db, config, clock, billingEnabled)
  routes.get('/wallet', async (c) => {
    const balance = await walletBalance(db, c.get('account').id, clock())
    return c.json(balance satisfies z.output<typeof walletResponse>)
  })
  routes.get('/wallet/entries', async (c) => {
    const query = pageQuery.safeParse(c.req.query())
    if (!query.success) return fail(c, 'invalid_cursor')
    const { cursor, limit = 50 } = query.data
    const position = cursor === undefined ? undefined : ledgerCursor.safeParse(decodeCursor(cursor))
    if (position && !position.success) return fail(c, 'invalid_cursor')
    const rows = await db.select({
      id: ledger.id, reference: ledger.reference, lotId: ledger.lotId, requestId: ledger.requestId,
      action: ledger.action, reason: ledger.reason, amount: ledger.amount, createdAt: ledger.createdAt,
      source: { type: creditLots.sourceType, reference: creditLots.sourceRef, bucket: creditLots.bucket },
    }).from(ledger).leftJoin(creditLots, eq(ledger.lotId, creditLots.id)).where(and(
      eq(ledger.accountId, c.get('account').id), position ? lt(ledger.id, BigInt(position.data)) : undefined,
    )).orderBy(desc(ledger.id)).limit(limit + 1)
    const items = rows.slice(0, limit).map(({ id, createdAt, ...entry }) => ({
      ...entry, id: id.toString(), createdAt: createdAt.toISOString(),
    }))
    return c.json({
      items, nextCursor: rows.length > limit ? encodeCursor(items.at(-1)!.id) : null,
    } satisfies z.output<typeof entriesResponse>)
  })
  routes.get('/usage', async (c) => {
    const query = pageQuery.safeParse(c.req.query())
    if (!query.success) return fail(c, 'invalid_cursor')
    const { cursor, limit = 50 } = query.data
    const position = usagePosition(cursor)
    if (position === null) return fail(c, 'invalid_cursor')
    const rows = await db.select().from(aiRequests).where(and(
      eq(aiRequests.accountId, c.get('account').id), isNotNull(aiRequests.finishedAt),
      position ? or(lt(aiRequests.finishedAt, position.at),
        and(eq(aiRequests.finishedAt, position.at), lt(aiRequests.id, position.id))) : undefined,
    )).orderBy(desc(aiRequests.finishedAt), desc(aiRequests.id)).limit(limit + 1)
    return c.json({
      items: rows.slice(0, limit).map(requestSummary),
      nextCursor: rows.length > limit ? encodeCursor(`${rows[limit - 1]!.finishedAt!.toISOString()}~${rows[limit - 1]!.id}`) : null,
    } satisfies z.output<typeof usageResponse>)
  })
  return routes
}


function profileRoute(routes: Hono<Env>, db: Database, config: ModelAvailability, clock: Clock, billingEnabled: boolean) {
  routes.get('/me', async (c) => {
    const { id } = c.get('account')
    const now = clock()
    const split = Boolean(config.LEDGER_SERVICE_SECRET)
    const [email, balance, chatRate, embeddingRate, paymentProfiles, planPeriods, gatewayAccess] = await Promise.all([
      verifiedEmail(db, id), walletBalance(db, id, now),
      split || (config.CHAT_MODEL ? currentRate(db, 'chat', now) : undefined),
      split || (config.EMBEDDING_MODEL ? currentRate(db, 'embedding', now) : undefined),
      db.select({ status: subscriptions.status }).from(subscriptions).where(eq(subscriptions.accountId, id)),
      planSummary(db, id, now),
      split && config.GATEWAY_SIGNING_KEY && config.AUTH_PUBLIC_ORIGIN
        ? issueGatewayAccess(c.get('account'), config.AUTH_PUBLIC_ORIGIN, Buffer.from(config.GATEWAY_SIGNING_KEY, 'base64').toString(), now)
        : undefined,
    ])
    const catalog = split && config.GATEWAY_CATALOG_FILE
      ? JSON.parse(await readFile(config.GATEWAY_CATALOG_FILE, 'utf8')) : undefined
    // Older gateway revisions published a list of labels without the context window.
    const models = meResponse.pick({ chatModels: true, chatContextWindow: true, transcription: true, title: true }).parse(
      Array.isArray(catalog) ? { chatModels: catalog } : catalog ?? {},
    )
    return c.json({
      id, email: email ?? null, credits: balance.available, gatewayAccess,
      subscription: paymentProfiles.find(({ status }) => ['active', 'trialing'].includes(status))?.status ?? null,
      billing: billingEnabled, billingPortal: billingEnabled && paymentProfiles.length > 0,
      entitlements: { byok: false }, planPeriods,
      chat: Boolean(chatRate),
      chatModels: models.chatModels, transcription: models.transcription, title: models.title,
      chatContextWindow: chatRate ? models.chatContextWindow ?? config.CHAT_CONTEXT_WINDOW : undefined,
      embeddingDimensions: embeddingRate ? config.EMBEDDING_DIMENSIONS! : null,
      embeddingProfile: embeddingRate ? config.EMBEDDING_PROFILE! : null,
    } satisfies z.output<typeof meResponse>)
  })
}
