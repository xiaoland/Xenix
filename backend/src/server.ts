import { startTelemetry } from './telemetry'
import { serve } from '@hono/node-server'
import { getConnInfo } from '@hono/node-server/conninfo'
import { createApp, createPrivateLedger } from './app'
import { loadConfig } from './config'
import { openDatabase } from './db'
import { startRecovery } from './recovery'

const config = loadConfig()
const stopTelemetry = startTelemetry(config)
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

const stopRecovery = startRecovery(app.commerce, config)

function drain(listener: typeof server) {
  return new Promise<void>(resolve => listener.close(() => resolve()))
}

let stopping = false
async function stop() {
  if (stopping) return
  stopping = true
  // Both HTTP listeners and background jobs share the pool.
  await Promise.all([drain(server), internal && drain(internal), stopRecovery()])
  await close()
  await stopTelemetry?.()
}
process.once('SIGINT', stop)
process.once('SIGTERM', stop)
