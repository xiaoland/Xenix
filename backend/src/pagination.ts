import { and, eq, lt, or, type AnyColumn } from 'drizzle-orm'
import { z } from 'zod'
import { pageQuery } from '../contract'
import { BusinessError } from './errors'

export type Page = z.infer<typeof pageQuery>

export function pagePosition(query: Page, table: { createdAt: AnyColumn; id: AnyColumn }) {
  const { limit = 50, cursor } = query
  if (cursor === undefined) return { limit }
  const value = Buffer.from(cursor, 'base64url').toString()
  const parsed = z.tuple([z.iso.datetime({ precision: 3 }), z.uuid()]).safeParse(value.split('~'))
  if (!parsed.success || Buffer.from(value).toString('base64url') !== cursor) throw new BusinessError('invalid_cursor')
  const [date, id] = parsed.data
  const at = new Date(date)
  return { limit, before: or(lt(table.createdAt, at), and(eq(table.createdAt, at), lt(table.id, id))) }
}

export function pageResult<T extends { createdAt: Date; id: string }, U>(rows: T[], limit: number, view: (row: T) => U) {
  const last = rows[limit - 1]
  return { items: rows.slice(0, limit).map(view), nextCursor: rows.length > limit
    ? Buffer.from(last!.createdAt.toISOString() + '~' + last!.id).toString('base64url') : null }
}
