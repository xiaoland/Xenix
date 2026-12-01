import { serve } from '@hono/node-server'
import { createApp } from './app'
import { loadConfig } from './config'
import { openDatabase } from './db'

const config = loadConfig()
const { db, close } = openDatabase(config.DATABASE_URL)
const app = createApp(db, config)
const server = serve({ fetch: app.fetch, hostname: config.HOST, port: config.PORT }, (info) => {
  console.log(`Xenix consumer API listening on ${config.HOST}:${info.port}`)
})

function stop() {
  server.close(() => void close())
}
process.once('SIGINT', stop)
process.once('SIGTERM', stop)
