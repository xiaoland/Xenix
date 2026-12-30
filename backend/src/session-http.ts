import type { Context } from 'hono'
import type { AuthService } from './auth-service'
import { fail, type Env } from './http'

/** Resolve a bearer token for private routes. Mutations recheck it under lockActiveSession. */
export function requireAccount(identify: AuthService['identify']) {
  return async (c: Context<Env>, next: () => Promise<void>) => {
    const { account, reason } = await identify(c.req.header('Authorization'), c.req.header('X-Xenix-Device'))
    if (!account) return fail(c, 'session_invalid', { reason })
    c.set('account', account)
    await next()
  }
}
