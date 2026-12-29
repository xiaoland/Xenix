import { lt, sql } from 'drizzle-orm'
import type { Database, Transaction } from './db'
import { providerCalls } from './schema'

// Reserve before contacting a paid provider. A timeout can still be billable.
export async function takeCall(db: Database | Transaction, provider: 'sms' | 'mbd', limit: number | undefined, now: Date) {
  if (limit === 0) return false
  const day = new Date(now.getTime() + 8 * 3600_000).toISOString().slice(0, 10)
  const rows = await db.insert(providerCalls).values({ provider, day, attempts: 1 })
    .onConflictDoUpdate({
      target: [providerCalls.provider, providerCalls.day],
      set: { attempts: sql`${providerCalls.attempts} + 1` },
      setWhere: limit === undefined ? undefined : lt(providerCalls.attempts, limit),
    }).returning({ attempts: providerCalls.attempts })
  return rows.length === 1
}
