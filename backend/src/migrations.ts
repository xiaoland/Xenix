import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { readMigrationFiles } from 'drizzle-orm/migrator'
import { drizzle } from 'drizzle-orm/node-postgres'
import { migrate } from 'drizzle-orm/node-postgres/migrator'
import { Client } from 'pg'
import { z } from 'zod'

const entry = z.object({ idx: z.int().nonnegative(), tag: z.string().regex(/^\d{4}_[a-z0-9_]+$/), when: z.int().positive() })

export function migrationFiles(migrationsFolder: string) {
  const journal = JSON.parse(readFileSync(join(migrationsFolder, 'meta/_journal.json'), 'utf8'))
  const rows = z.array(entry).nonempty().parse(journal.entries)
  const files = readdirSync(migrationsFolder).filter(name => name.endsWith('.sql')).sort()
  if (files.length !== rows.length || rows.some((r, i) =>
    i !== r.idx || !r.tag.startsWith(String(i).padStart(4, '0') + '_') ||
    files[i] !== r.tag + '.sql' || (i > 0 && r.when <= rows[i - 1]!.when))) {
    throw new Error('Migration files, order or timestamps disagree with the journal')
  }
  return readMigrationFiles({ migrationsFolder })
}

async function checkedPrefix(client: Client, files: ReturnType<typeof migrationFiles>) {
  const result = await client.query("select to_regclass('drizzle.__drizzle_migrations') is not null as installed")
  if (!result.rows[0].installed) return 0
  const history = await client.query('select hash, created_at from drizzle.__drizzle_migrations order by id')
  for (const [i, row] of history.rows.entries()) {
    const expected = files[i]
    if (!expected || row.hash !== expected.hash || Number(row.created_at) !== expected.folderMillis) {
      throw new Error('Database migration history diverges at index ' + i)
    }
  }
  return history.rows.length
}

// The session lock spans inspection, Drizzle's transaction and verification. Closing
// this dedicated connection releases it even when validation or DDL fails.
export async function migrateForward(connectionString: string, migrationsFolder: string) {
  const client = new Client({
    connectionString, connectionTimeoutMillis: 5000, lock_timeout: 5000,
    statement_timeout: 60000, idle_in_transaction_session_timeout: 30000,
  })
  try {
    await client.connect()
    const lock = await client.query("select pg_try_advisory_lock(hashtextextended('xenix:migrations',0)) as acquired")
    if (!lock.rows[0].acquired) throw new Error('Another migration is running')
    const files = migrationFiles(migrationsFolder)
    if (await checkedPrefix(client, files) === files.length) return
    await migrate(drizzle(client), { migrationsFolder })
    if (await checkedPrefix(client, files) !== files.length) throw new Error('Incomplete migration')
  } finally {
    await client.end()
  }
}
