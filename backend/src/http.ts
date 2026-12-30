import { errorInfo, trace, type TraceConfig } from './traces'
import { randomUUID } from 'node:crypto'
import type { Context, MiddlewareHandler } from 'hono'
import type { getConnInfo } from '@hono/node-server/conninfo'
import type { z } from 'zod'
import { problems, problemType, requestId, type ErrorCode, type errorResponse } from '../contract'
import type { Account } from './accounts'

export type Env = { Variables: { account: Account; rejection?: { id: string; code: string; reason?: string } } }

export function requestFailures(config: TraceConfig, stage: 'http.request' | 'ledger.http'): MiddlewareHandler<Env> {
  return async (c, next) => {
    const start = Date.now()
    await next()
    if (c.res.status < 400 && !c.var.rejection) return
    const submitted = requestId.safeParse(c.req.header('X-Request-ID'))
    const id = c.var.rejection?.id ?? submitted.data ?? randomUUID()
    trace(config, id, start, { stage, result: c.var.rejection?.code ?? String(c.res.status), detail: {
      method: c.req.method, path: c.req.path, status: c.res.status, reason: c.var.rejection?.reason, error: c.error && errorInfo(c.error),
    } })
  }
}
export type ConnectionInfo = typeof getConnInfo

export function errorBody(code: ErrorCode, id: string, statusUrl?: string): z.output<typeof errorResponse> {
  return { type: problemType(code), ...problems[code], requestId: id, ...(statusUrl ? { statusUrl } : {}) }
}

export function fail(c: Context, code: ErrorCode, options?: { retryAfter?: number; statusUrl?: string; reason?: string }) {
  const submitted = requestId.safeParse(c.req.header('X-Request-ID'))
  const id = c.res.headers.get('X-Request-ID') ?? (submitted.success ? submitted.data : randomUUID())
  c.set('rejection', { id, code, reason: options?.reason })
  if (submitted.success) c.header('X-Request-ID', id)
  c.header('Cache-Control', 'no-store')
  if (code === 'rate_limited') c.header('Retry-After', String(options?.retryAfter ?? 1))
  const problem = errorBody(code, id, options?.statusUrl)
  return c.json(problem, problems[code].status, { 'Content-Type': 'application/problem+json' })
}

export async function jsonInput(c: Context): Promise<unknown> {
  try { return await c.req.json() }
  catch (error) {
    c.error = error instanceof Error ? error : new Error(String(error))
  }
}

export function validate<T extends z.ZodType>(c: Context, schema: T, value: unknown) {
  const result = schema.safeParse(value)
  if (!result.success) c.error ??= result.error
  return result
}

export async function body<T extends z.ZodType>(c: Context, schema: T) {
  return validate(c, schema, await jsonInput(c))
}
