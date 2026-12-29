import { spawn } from 'node:child_process'
import { createInterface } from 'node:readline'
import { randomBytes } from 'node:crypto'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import type { RuntimeConfig } from './gateway-pricing'

export const agentBinary = process.env.AGENTGATEWAY_BIN ?? join(dirname(process.execPath), 'agentgateway')
type Route = RuntimeConfig['chat']
type Target = Pick<Route, 'model' | 'baseUrl' | 'apiKey'>
export function alias(runtime: RuntimeConfig, route: Route) {
  if (route === runtime.embedding) return 'embedding'
  if (route === runtime.title) return 'title'
  return route.label ?? 'chat'
}

// Only these private aliases are sent to the unmodified gateway. It owns provider
// credentials, protocol handling and failover. The desktop never supplies an upstream URL.
export function agentConfig(runtime: RuntimeConfig, port: number, secret: string) {
  const models = []
  const virtualModels = []
  for (const route of [runtime.chat, ...runtime.alternatives ?? [], runtime.title, runtime.embedding]) {
    if (!route) continue
    const name = alias(runtime, route)
    const endpoints: Target[] = [route, ...route.pool ?? []]
    const targets = []
    for (const [priority, target] of endpoints.entries()) {
      const label = endpoints.length === 1 ? name : name + '-' + priority
      const direct = new URL(target.baseUrl).hostname === 'api.deepseek.com'
      models.push({
        name: label, provider: 'openAI',
        ...(endpoints.length > 1 && { visibility: 'internal' }),
        params: { apiKey: target.apiKey, baseUrl: target.baseUrl, model: target.model },
        responseHeaders: { set: { 'x-xenix-source': direct ? 'deepseek' : 'bailian' } },
        ...(route === runtime.title && { overrides: { enable_thinking: false, stream: false } }),
        ...(endpoints.length > 1 && {
          health: { unhealthyExpression: 'response.code == 429', eviction: { consecutiveFailures: 1, duration: '8s' } },
        }),
      })
      targets.push({ model: label, priority })
    }
    if (targets.length > 1) virtualModels.push({ name, routing: { failover: { targets } } })
  }
  return {
    config: { adminAddr: 'off', statsAddr: 'off', readinessAddr: 'off' },
    frontendPolicies: { http: { maxBufferSize: 32 * 1024 * 1024 } },
    gateways: { default: { port, bindAddress: '127.0.0.1' } },
    llm: {
      models, virtualModels,
      policies: {
        apiKey: { keys: [{ key: secret }] },
        // Retry only explicit rate refusal, never an ambiguous transport failure.
        retry: { codes: [429], attempts: virtualModels.length ? 1 : 0, backoff: '100ms' },
      },
    },
  }
}

type Instance = { revision: string; url: string; secret: string; alive(): boolean; stop(): void }
let active: Instance | undefined
let starting: Promise<Instance> | undefined
let sequence = 0

async function start(runtime: RuntimeConfig): Promise<Instance> {
  const secret = randomBytes(32).toString('hex')
  const port = 12000 + (++sequence % 20000)
  const dir = await mkdtemp(join(tmpdir(), 'xenix-agent-'))
  const file = join(dir, 'gateway.json')
  await writeFile(file, JSON.stringify(agentConfig(runtime, port, secret)), { mode: 0o600 })
  const child = spawn(agentBinary, ['-f', file], {
    cwd: dir, env: { HOME: dir, RUST_LOG: 'warn', TOKIO_WORKER_THREADS: '2' }, stdio: ['ignore', 'pipe', 'pipe'],
  })
  const credentials = [secret, ...[runtime.chat, ...runtime.alternatives ?? [], runtime.title, runtime.embedding]
    .flatMap(route => route ? [route.apiKey, ...route.pool?.map(target => target.apiKey) ?? []] : [])]
  for (const input of [child.stdout, child.stderr]) {
    createInterface({ input }).on('line', line => {
      console.error(JSON.stringify({ event: 'xenix.agentgateway', configRevision: runtime.revision,
        message: credentials.reduce((text, key) => text.replaceAll(key, '[redacted]'), line) }))
    })
  }
  const instance: Instance = {
    revision: runtime.revision, url: 'http://127.0.0.1:' + port + '/v1', secret,
    alive: () => child.exitCode === null && child.signalCode === null && !child.killed,
    stop: () => { child.kill('SIGTERM') },
  }
  let failed = false
  let reason: unknown
  child.once('error', error => { failed = true; reason = error })
  child.once('close', (code, signal) => {
    if (!child.killed) console.error('Agentgateway exited', { revision: runtime.revision, code, signal })
    void rm(dir, { recursive: true, force: true }).catch(error => console.error('Agentgateway cleanup', error))
  })
  const end = Date.now() + 10000
  while (!failed && instance.alive() && Date.now() < end) {
    const response = await fetch(instance.url + '/models', {
      headers: { Authorization: 'Bearer ' + secret }, signal: AbortSignal.timeout(1000),
    }).catch(error => { reason = error; return undefined })
    if (response) {
      await response.body?.cancel()
      if (response.ok) return instance
      reason = new Error('Agentgateway readiness HTTP ' + response.status)
      break
    }
    await delay(35)
  }
  instance.stop()
  throw new Error('Agentgateway startup failed, exit=' + child.exitCode + ', signal=' + child.signalCode, { cause: reason })
}

// A new sealed revision receives a new process. Allow the previous generation to drain.
export async function agent(runtime: RuntimeConfig): Promise<Instance> {
  if (active?.revision === runtime.revision && active.alive()) return active
  if (!starting) starting = start(runtime).then(next => {
    const old = active
    active = next
    if (old?.alive()) setTimeout(old.stop, 620_000).unref()
    return next
  }).finally(() => { starting = undefined })
  const result = await starting
  if (result.revision !== runtime.revision) throw new Error('Gateway revision changed')
  return result
}
