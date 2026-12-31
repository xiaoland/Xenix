import { backgroundFailure, type TraceConfig } from './traces'
import { costCollection } from './cost-job'
import type { Config } from './config'
import { expireResponses } from './response-events'
import { pruneAuth } from './auth-store'
import type { Commerce } from './commerce'
import { recoverWallets } from './wallet'

// One in-flight execution per task. A stalled provider must not block unrelated recovery.
export function recoveryJobs(tasks: Record<string, () => Promise<unknown>>, config: TraceConfig) {
  const running = new Map<string, Promise<void>>()
  let closed = false
  return {
    tick() {
      if (closed) return
      for (const [name, run] of Object.entries(tasks)) {
        if (running.has(name)) continue
        const started = Date.now()
        const job = Promise.resolve().then(run).then(() => {}, error => {
          backgroundFailure(config, 'recovery.job', name, error, started)
        }).finally(() => running.delete(name))
        running.set(name, job)
      }
    },
    async drain() {
      closed = true
      await Promise.all(running.values())
    },
  }
}

export function startRecovery(commerce: Commerce, config: Config) {
  const { db, clock } = commerce
  const costs = costCollection(db, clock, config)
  const jobs = recoveryJobs({
    responses: () => expireResponses(db, clock),
    wallet: () => recoverWallets(db, clock),
    sessions: () => pruneAuth(db, clock),
    payments: () => commerce.recover(),
  }, config)
  function recover() {
    costs.tick()
    jobs.tick()
  }
  const timer = setInterval(recover, config.WALLET_RECOVERY_INTERVAL_MS)
  recover()
  return async () => {
    clearInterval(timer)
    await Promise.all([jobs.drain(), costs.drain()])
  }
}
