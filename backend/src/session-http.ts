import type { Context } from 'hono'
import { sessionAccount } from './accounts'
import type { Clock } from './clock'
import type { Database } from './db'
import { fail, type Env } from './http'

/** Resolve a bearer token for private routes. Mutations recheck it under lockActiveSession. */
export function requireAccount(db: Database, clock: Clock) {
  return async (c: Context<Env>, next: () => Promise<void>) => {
    const account = await sessionAccount(db, clock(), c.req.header('Authorization'))
    if (!account) return fail(c, 'session_invalid')
    c.set('account', account)
    await next()
  }
}
