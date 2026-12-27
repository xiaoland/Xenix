import { serve } from '@hono/node-server'
import { getConnInfo } from '@hono/node-server/conninfo'
import { createApp } from './app'
import { loadConfig } from './config'
import { openDatabase } from './db'
import { createPrivateLedger } from './private-ledger'
import { startRecovery } from './recovery'

const config = loadConfig()
const { db, close } = openDatabase(config.DATABASE_URL)
const clock = () => new Date()
const app = createApp(db, config, { clock, connectionInfo: getConnInfo })
const server = serve({ fetch: app.fetch, hostname: config.HOST, port: config.PORT }, (info) => {
  console.log(`Xenix consumer API listening on ${config.HOST}:${info.port}`)
})

const internal = config.LEDGER_SERVICE_SECRET && serve({
  fetch: createPrivateLedger(db, config, clock, config.LEDGER_SERVICE_SECRET).fetch,
  hostname: '127.0.0.1', port: 8790,
})

const stopRecovery = startRecovery(app.commerce, config.WALLET_RECOVERY_INTERVAL_MS)

function stop() {
  if (internal) internal.close()
  const stopped = stopRecovery()
  server.close(() => void stopped.then(close))
}
process.once('SIGINT', stop)
process.once('SIGTERM', stop)
