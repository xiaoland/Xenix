import { lt } from 'drizzle-orm'
import type { z } from 'zod'
import type { responseEventRequest } from '../contract'
import { lockActiveSession, type Account } from './accounts'
import type { Clock } from './clock'
import type { Database } from './db'
import { BusinessError } from './errors'
import { responseEvents } from './schema'

export function responseRecorder(db: Database, clock: Clock) {
  return (account: Account, event: z.infer<typeof responseEventRequest>) => db.transaction(async tx => {
    const createdAt = await lockActiveSession(tx, account, clock)
    if (!createdAt) throw new BusinessError('session_invalid')
    const terminal = ['completed', 'stopped', 'failed'].includes(event.action)
    if (terminal !== Boolean(event.response)) throw new BusinessError('invalid_request')
    await tx.insert(responseEvents).values({ ...event, accountId: account.id, createdAt }).onConflictDoNothing()
  })
}

export function expireResponses(db: Database, clock: Clock) {
  const cutoff = new Date(clock().getTime() - 30 * 86400_000)
  return db.delete(responseEvents).where(lt(responseEvents.createdAt, cutoff))
}
