import { randomUUID } from 'node:crypto'
import { and, eq, sql } from 'drizzle-orm'
import type { z } from 'zod'
import { digest } from './accounts'
import type { Commerce } from './commerce'
import type { Config } from './config'
import type { Transaction } from './db'
import { BusinessError } from './errors'
import { operationsAudit } from './schema'

type Command = { key: string; body: { reason: string } }
type Change<T> = { result: T; before?: unknown; after: unknown }

export function auditCommands({ db, clock }: Commerce, config: Config) {
  return async function command<T>(action: string, reference: string, input: Command, response: z.ZodType<T>,
    apply: (tx: Transaction, auditId: string) => Promise<Change<T>>,
  ): Promise<T> {
    const actor = config.ADMIN_ACTOR!
    const key = input.key
    const inputHash = digest(JSON.stringify([action, reference, input.body]))
    return db.transaction(async (tx) => {
      await tx.execute(sql`select pg_advisory_xact_lock(hashtextextended(${'admin:' + actor + ':' + key}, 0))`)
      const [old] = await tx.select().from(operationsAudit).where(and(
        eq(operationsAudit.actor, actor), eq(operationsAudit.key, key)))
      if (old) {
        if (old.inputHash !== inputHash) throw new BusinessError('idempotency_conflict')
        return response.parse(old.result)
      }
      const id = randomUUID()
      const { before, after, result } = await apply(tx, id)
      const value = response.parse(result)
      await tx.insert(operationsAudit).values({ id, actor, key, action, reference, inputHash,
        reason: input.body.reason, before, after, result: value, createdAt: clock() })
      return value
    })
  }
}
