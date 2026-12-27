import { readFile } from 'node:fs/promises'
import { Client } from 'pg'

const [name, size = '100'] = process.argv.slice(2)
if (name !== 'gateway-model' || !/^[1-9][0-9]{0,3}$/.test(size) || !process.env.BACKFILL_DATABASE_URL) {
  throw new Error('Provide BACKFILL_DATABASE_URL and gateway-model [batch size 1-9999]')
}
const sql = await readFile(new URL('../backfills/gateway-model.sql', import.meta.url), 'utf8')
const client = new Client({ connectionString: process.env.BACKFILL_DATABASE_URL, statement_timeout: 30000 })
try {
  await client.connect()
  const result = await client.query(sql, [Number(size)])
  console.log('updated', result.rowCount)
} finally {
  await client.end()
}
