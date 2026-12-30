import { errorInfo } from './traces'
import { readFileSync } from 'node:fs'
import { takeCall } from './budget'
import { Commerce } from './commerce'
import { loadConfig } from './config'
import { openDatabase } from './db'
import { jinshujuStore } from './jinshuju'
import { mbdProvider } from './mbd'
import { reviewAccount } from './account-review'
import { reviewStore } from './store-review'

const config = loadConfig()
const { db, close } = openDatabase(config.DATABASE_URL)
try {
  const clock = () => new Date()
  const mbd = mbdProvider(config, () => takeCall(db, 'mbd', config.MBD_DAILY_LIMIT, clock()))
  const input = JSON.parse(readFileSync(0, 'utf8'))
  const review = input?.action?.endsWith('-account') || input?.action === 'unbind-device' ? reviewAccount : reviewStore
  const result = await review(new Commerce(db, clock, { mbd }, jinshujuStore(config)), config, input)
  console.log(JSON.stringify(result))
} catch (error) {
  console.error(JSON.stringify({ event: 'xenix.review', error: errorInfo(error) }))
  console.error('操作未确认，请核查账号、交易及审计记录。重试时保持原操作编号。')
  process.exitCode = 1
} finally {
  await close()
}
