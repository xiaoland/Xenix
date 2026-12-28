import { readFileSync } from 'node:fs'
import { takeCall } from './budget'
import { Commerce } from './commerce'
import { loadConfig } from './config'
import { openDatabase } from './db'
import { jinshujuStore } from './jinshuju'
import { mbdProvider } from './mbd'
import { reviewStore } from './store-review'

const config = loadConfig()
const { db, close } = openDatabase(config.DATABASE_URL)
try {
  const clock = () => new Date()
  const mbd = mbdProvider(config, () => takeCall(db, 'mbd', config.MBD_DAILY_LIMIT, clock()))
  const result = await reviewStore(new Commerce(db, clock, { mbd }, jinshujuStore(config)), config, JSON.parse(readFileSync(0, 'utf8')))
  console.log(JSON.stringify(result))
} catch {
  console.error('核款未确认，请先查订单、退款及审计记录。重试时保持原操作编号。')
  process.exitCode = 1
} finally {
  await close()
}
