import { pruneAuth } from './auth'
import type { Commerce } from './commerce'
import { recoverWallets } from './wallet'

export function startRecovery(commerce: Commerce, intervalMs: number) {
  const { db, clock } = commerce
  let running: Promise<void> | undefined
  function recover() {
    if (running) return
    running = Promise.allSettled([recoverWallets(db, clock), pruneAuth(db, clock), commerce.recover()]).then((results) => {
      if (results.some((result) => result.status === 'rejected')) console.error('Consumer background recovery failed')
    }).finally(() => { running = undefined })
  }
  const timer = setInterval(recover, intervalMs)
  recover()
  return async () => {
    clearInterval(timer)
    await running
  }
}
