import { ledgerPage, usagePage } from './account-store'
import { profile, type ModelAvailability } from './profile'
import { Hono } from 'hono'
import { z } from 'zod'
import { pageQuery, type entriesResponse, type usageResponse, type walletResponse } from '../contract'
import type { Database } from './db'
import { requestSummary } from './request-store'
import { fail, type Env } from './http'
import type { Clock } from './clock'
import { walletBalance } from './wallet'

const cursorId = z.uuid()
const cursorDate = z.iso.datetime({ precision: 3 })
const ledgerCursor = z.string().regex(/^[1-9]\d{0,18}$/).refine((value) => BigInt(value) <= 9_223_372_036_854_775_807n)
const encodeCursor = (cursor: string) => Buffer.from(cursor).toString('base64url')
function decodeCursor(cursor: string) {
  const value = Buffer.from(cursor, 'base64url').toString()
  return encodeCursor(value) === cursor ? value : ''
}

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
  routes.get('/me', async c => c.json(await profile(db, config, clock, billingEnabled, c.get('account'))))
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
    const rows = await ledgerPage(db, c.get('account').id, limit, position?.data ? BigInt(position.data) : undefined)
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
    const rows = await usagePage(db, c.get('account').id, limit, position)
    return c.json({
      items: rows.slice(0, limit).map(requestSummary),
      nextCursor: rows.length > limit ? encodeCursor(`${rows[limit - 1]!.finishedAt!.toISOString()}~${rows[limit - 1]!.id}`) : null,
    } satisfies z.output<typeof usageResponse>)
  })
  return routes
}
