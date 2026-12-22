import { fileURLToPath } from 'node:url'
import 'dotenv/config'
import { migrate } from 'drizzle-orm/node-postgres/migrator'
import { z } from 'zod'
import { openDatabase } from './db'

const { db, close } = openDatabase(z.url().parse(process.env.DATABASE_URL))
try {
  await migrate(db, { migrationsFolder: fileURLToPath(new URL('../drizzle', import.meta.url)) })
} finally {
  await close()
}
