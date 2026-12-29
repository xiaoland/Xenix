import { conversationUsage, ledgerPage, usagePage } from './account-store'
import { profile, type ModelAvailability } from './profile'
import { z } from 'zod'
import { type pageQuery, type entriesResponse, type usageResponse } from '../contract'
import type { Database } from './db'
import { requestSummary } from './request-store'
import { BusinessError } from './errors'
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
  type Page = z.output<typeof pageQuery>
  async function entries(accountId: string, { cursor, limit = 50 }: Page) {
    const position = cursor === undefined ? undefined : ledgerCursor.safeParse(decodeCursor(cursor))
    if (position && !position.success) throw new BusinessError('invalid_cursor')
    const rows = await ledgerPage(db, accountId, limit, position?.data ? BigInt(position.data) : undefined)
    const items = rows.slice(0, limit).map(({ id, createdAt, ...entry }) => ({
      ...entry, id: id.toString(), createdAt: createdAt.toISOString(),
    }))
    return {
      items, nextCursor: rows.length > limit ? encodeCursor(items.at(-1)!.id) : null,
    } satisfies z.output<typeof entriesResponse>
  }

  async function usage(accountId: string, { cursor, limit = 50 }: Page) {
    const position = usagePosition(cursor)
    if (position === null) throw new BusinessError('invalid_cursor')
    const rows = await usagePage(db, accountId, limit, position)
    return {
      items: rows.slice(0, limit).map(requestSummary),
      nextCursor: rows.length > limit ? encodeCursor(`${rows[limit - 1]!.finishedAt!.toISOString()}~${rows[limit - 1]!.id}`) : null,
    } satisfies z.output<typeof usageResponse>
  }

  return {
    profile: profile.bind(null, db, config, clock, billingEnabled),
    balance: (accountId: string) => walletBalance(db, accountId, clock()),
    entries, usage,
    async conversation(accountId: string, id: string) {
      const { charged, pending, since } = await conversationUsage(db, accountId, id)
      return { charged, pending, since: since?.toISOString() ?? null }
    },
  }
}
