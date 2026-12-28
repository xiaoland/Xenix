import { costCollection } from './cost-job'
import type { Config } from './config'
import { pruneAuth } from './auth'
import type { Commerce } from './commerce'
import { recoverWallets } from './wallet'

export function startRecovery(commerce: Commerce, config: Config) {
  const { db, clock } = commerce
  const costs = costCollection(db, clock, config)
  let running: Promise<void> | undefined
  function recover() {
    costs.tick()
    if (running) return
    running = Promise.allSettled([recoverWallets(db, clock), pruneAuth(db, clock), commerce.recover()]).then((results) => {
      if (results.some((result) => result.status === 'rejected')) console.error('Consumer background recovery failed')
    }).finally(() => { running = undefined })
  }
  const timer = setInterval(recover, config.WALLET_RECOVERY_INTERVAL_MS)
  recover()
  return async () => {
    clearInterval(timer)
    await Promise.all([running, costs.drain()])
  }
}
