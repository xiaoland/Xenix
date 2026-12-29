import { eq, sql } from 'drizzle-orm'
import { drizzle } from 'drizzle-orm/node-postgres'
import { Pool } from 'pg'
import * as schema from './schema'

export function openDatabase(connectionString: string) {
  const pool = new Pool({ connectionString, connectionTimeoutMillis: 5000 })
  return { db: drizzle(pool, { schema }), close: () => pool.end() }
}

export type Database = ReturnType<typeof openDatabase>['db']
export type Transaction = Parameters<Parameters<Database['transaction']>[0]>[0]

export async function checkDatabase(db: Database) {
  await db.select({ migrated: schema.accounts.legacyCheckoutAt }).from(schema.orders)
    .innerJoin(schema.accounts, eq(schema.accounts.id, schema.orders.accountId)).limit(0)
}

export async function advisoryLock(tx: Transaction, key: string) {
  await tx.execute(sql`select pg_advisory_xact_lock(hashtextextended(${key}, 0))`)
}
