import { isIP } from 'node:net'
import { Hono } from 'hono'
import { z } from 'zod'
import { callbackQuery, callbackResponse, challengeRequest, doubleDeliveryConfig, doubleWechatRequest, verifyRequest, type identitiesResponse, type pendingResponse, type sessionsResponse, type verifyResponse } from '../contract'
import { identitySummary, sessionAccount, type Account } from './accounts'
import type { AuthProviders } from './auth-providers'
import { loopback, type Config } from './config'
import type { Database } from './db'
import { body, fail, type ConnectionInfo, type Env } from './http'
import type { Clock } from './clock'
import { signer, type AuthContext } from './auth-context'
import { accountChanges } from './auth-account'
import { listIdentities, listSessions, pendingWechat } from './auth-store'
import { issueChallenge } from './auth-issue'
import { verifyProof, wechatCallback } from './auth-verify'

const uuid = z.uuid()
const stateQuery = z.strictObject({ state: z.base64url().length(43) })
type Identify = (authorization?: string) => Promise<Account | undefined>

export function createAuthRoutes(db: Database, config: Config, providers: AuthProviders, clock: Clock, connInfo?: ConnectionInfo) {
  const publicRoutes = new Hono<Env>()
  const privateRoutes = new Hono<Env>()
  const controls = new Hono<Env>()
  const sign = signer(config)
  const auth = { db, config, providers, clock, sign }
  const identify = (authorization?: string) => sessionAccount(db, clock(), authorization)
  challengeIssueRoute(publicRoutes, auth, identify, connInfo)
  challengeVerifyRoute(publicRoutes, auth, identify)
  wechatCallbackRoute(publicRoutes, auth)
  accountRoutes(privateRoutes, auth)
  testControls(controls, auth)
  return { publicRoutes, privateRoutes, controls: providers.controls ? controls : undefined }
}

// The local proxy must overwrite X-Forwarded-For with a single connection address.
export function challengeSource(peer: string, forwarded: string | undefined, trusted: boolean) {
  if (trusted && loopback(peer.replace(/^::ffff:/i, '')) && forwarded && isIP(forwarded)) return forwarded
  return peer
}

function challengeIssueRoute(publicRoutes: Hono<Env>, auth: AuthContext, identify: Identify, connInfo?: ConnectionInfo) {
  publicRoutes.post('/auth/challenges', async (c) => {
    const parsed = await body(c, challengeRequest)
    if (!parsed.success) return fail(c, 'invalid_request')
    const input = parsed.data
    const account = input.purpose === 'login' ? undefined : await identify(c.req.header('Authorization'))
    if (input.purpose !== 'login' && !account) return fail(c, 'session_invalid')

    const source = challengeSource(connInfo?.(c).remote.address ?? 'local', c.req.header('X-Forwarded-For'), auth.config.TRUST_LOCAL_PROXY)
    const response = await issueChallenge(auth, input, account, source)
    if ('error' in response) return fail(c, response.error, { retryAfter: response.retryAfter })
    return c.json(response, 201)
  })
}

function challengeVerifyRoute(publicRoutes: Hono<Env>, auth: AuthContext, identify: Identify) {
  const { config } = auth
  publicRoutes.post('/auth/challenges/:id/verify', async (c) => {
    const id = uuid.safeParse(c.req.param('id'))
    const input = await body(c, verifyRequest)
    if (!id.success || !input.success) return fail(c, 'invalid_request')
    if (!config.AUTH_SECRET) return fail(c, 'invalid_proof')
    const account = await identify(c.req.header('Authorization'))
    const result = await verifyProof(auth, { id: id.data, input: input.data, account })
    if ('error' in result) return fail(c, result.error, { retryAfter: result.retryAfter })
    if ('pending' in result) return c.json({ status: 'pending' } satisfies z.output<typeof pendingResponse>, 202)
    return c.json(result satisfies z.output<typeof verifyResponse>)
  })
}

function wechatCallbackRoute(publicRoutes: Hono<Env>, auth: AuthContext) {
  publicRoutes.get('/auth/wechat/callback', async (c) => {
    c.header('Referrer-Policy', 'no-referrer')
    c.header('Content-Security-Policy', "default-src 'none'; frame-ancestors 'none'")
    const input = callbackQuery.safeParse(c.req.query())
    if (!input.success) return fail(c, 'invalid_callback')
    const final = await wechatCallback(auth, input.data)
    if ('error' in final) return fail(c, final.error)
    return c.html(callbackResponse.options[final.approved ? 0 : 1]!)
  })
}

function accountRoutes(privateRoutes: Hono<Env>, auth: AuthContext) {
  const { db, clock } = auth
  privateRoutes.get('/me/identities', async (c) => {
    const records = await listIdentities(db, c.get('account').id)
    return c.json({ identities: records.map(identitySummary) } satisfies z.output<typeof identitiesResponse>)
  })

  privateRoutes.get('/auth/sessions', async (c) => {
    const account = c.get('account')
    const records = await listSessions(db, account.id, clock())
    return c.json({ sessions: records.map(({ id, createdAt, expiresAt }) => ({
      id, createdAt: createdAt.toISOString(), expiresAt: expiresAt.toISOString(), current: id === account.sessionId,
    })) } satisfies z.output<typeof sessionsResponse>)
  })

  const changes = accountChanges(auth)
  privateRoutes.delete('/me/identities/:id', async (c) => {
    const id = uuid.safeParse(c.req.param('id'))
    if (!id.success) return fail(c, 'not_found')
    const account = c.get('account')
    const error = await changes.unlink(account, id.data, c.req.header('X-Reauth-Proof'))
    return error ? fail(c, error) : c.body(null, 204)
  })

  privateRoutes.delete('/auth/session', async (c) => {
    const account = c.get('account')
    const error = await changes.logout(account)
    return error ? fail(c, error) : c.body(null, 204)
  })

  privateRoutes.delete('/auth/sessions/:id', async (c) => {
    const id = uuid.safeParse(c.req.param('id'))
    if (!id.success) return fail(c, 'not_found')
    const account = c.get('account')
    const error = await changes.revoke(account, id.data, c.req.header('X-Reauth-Proof'))
    return error ? fail(c, error) : c.body(null, 204)
  })

  privateRoutes.delete('/auth/sessions', async (c) => {
    const account = c.get('account')
    const error = await changes.revokeAll(account, c.req.header('X-Reauth-Proof'))
    return error ? fail(c, error) : c.body(null, 204)
  })
}

function testControls(controls: Hono<Env>, { db, providers, clock, sign }: AuthContext) {
  if (providers.controls) {
    const { email, sms, wechat } = providers.controls
    controls.get('/outbox/:id', (c) => {
      const message = email?.read(c.req.param('id')) ?? sms?.read(c.req.param('id'))
      return message ? c.json(message) : fail(c, 'not_found')
    })
    controls.post('/delivery/:kind', async (c) => {
      const kind = c.req.param('kind')
      const sender = kind === 'email' ? email : kind === 'sms' ? sms : undefined
      if (!sender) return fail(c, 'not_found')
      const input = await body(c, doubleDeliveryConfig)
      if (!input.success) return fail(c, 'invalid_request')
      sender.result = input.data.result
      return c.body(null, 204)
    })
    if (wechat) {
      const activeState = (state: string) => pendingWechat(db, sign('state', state), clock())
      controls.get('/wechat/authorize', async (c) => {
        const input = stateQuery.safeParse(c.req.query())
        if (!input.success) return fail(c, 'invalid_request')
        return await activeState(input.data.state) ? c.json(input.data) : fail(c, 'not_found')
      })
      controls.post('/wechat/authorize', async (c) => {
        const input = await body(c, doubleWechatRequest)
        if (!input.success) return fail(c, 'invalid_request')
        const { state, result } = input.data
        const challenge = await activeState(state)
        if (!challenge) return fail(c, 'not_found')
        const subject = 'subject' in input.data ? input.data.subject : undefined
        return c.json({ callbackUrl: wechat.callback(state, providers.callbackUrl, result, challenge.expiresAt, subject) })
      })
    }
  }
}
