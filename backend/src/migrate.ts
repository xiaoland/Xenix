import { fileURLToPath } from 'node:url'
import 'dotenv/config'
import { z } from 'zod'
import { migrateForward } from './migrations'

await migrateForward(z.url().parse(process.env.DATABASE_URL), fileURLToPath(new URL('../drizzle', import.meta.url)))
