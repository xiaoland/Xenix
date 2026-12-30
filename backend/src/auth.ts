import { isIP } from 'node:net'
import { Hono } from 'hono'
import { z } from 'zod'
import { callbackQuery, callbackResponse, challengeRequest, doubleDeliveryConfig, doubleWechatRequest,
  verifyRequest, type identitiesResponse, type pendingResponse, type sessionsResponse, type verifyResponse } from '../contract'
import { loopback } from './config'
import { body, fail, validate, type ConnectionInfo, type Env } from './http'
import type { AuthService } from './auth-service'

const uuid = z.uuid()
const stateQuery = z.strictObject({ state: z.base64url().length(43) })

export function createAuthRoutes(auth: AuthService, trustProxy: boolean, connInfo?: ConnectionInfo) {
  const publicRoutes = new Hono<Env>()
  const privateRoutes = new Hono<Env>()
  challengeIssueRoute(publicRoutes, auth, trustProxy, connInfo)
  challengeVerifyRoute(publicRoutes, auth)
  wechatCallbackRoute(publicRoutes, auth)
  accountRoutes(privateRoutes, auth)
  const controls = auth.controls && testControls(auth.controls)
  return { publicRoutes, privateRoutes, controls }
}

// The local proxy must overwrite X-Forwarded-For with a single connection address.
export function challengeSource(peer: string, forwarded: string | undefined, trusted: boolean) {
  if (trusted && loopback(peer.replace(/^::ffff:/i, '')) && forwarded && isIP(forwarded)) return forwarded
  return peer
}

function challengeIssueRoute(publicRoutes: Hono<Env>, auth: AuthService, trustProxy: boolean, connInfo?: ConnectionInfo) {
  publicRoutes.post('/auth/challenges', async (c) => {
    const parsed = await body(c, challengeRequest)
    if (!parsed.success) return fail(c, 'invalid_request')
    const input = parsed.data
    const identity = input.purpose === 'login' ? undefined : await auth.identify(c.req.header('Authorization'), c.req.header('X-Xenix-Device'))
    if (identity && !identity.account) return fail(c, 'session_invalid', { reason: identity.reason })

    const source = challengeSource(connInfo?.(c).remote.address ?? 'local', c.req.header('X-Forwarded-For'), trustProxy)
    const response = await auth.issue(input, identity?.account, source, c.req.header('X-Request-ID'), c.req.header('X-Xenix-Device'))
    if ('error' in response) return fail(c, response.error, { retryAfter: response.retryAfter })
    return c.json(response, 201)
  })
}

function challengeVerifyRoute(publicRoutes: Hono<Env>, auth: AuthService) {
  publicRoutes.post('/auth/challenges/:id/verify', async (c) => {
    const id = validate(c, uuid, c.req.param('id'))
    const input = await body(c, verifyRequest)
    if (!id.success || !input.success) return fail(c, 'invalid_request')
    const { account } = await auth.identify(c.req.header('Authorization'), c.req.header('X-Xenix-Device'))
    const result = await auth.verify({ id: id.data, input: input.data, account,
      device: c.req.header('X-Xenix-Device'), notice: c.req.header('X-Xenix-Notice') })
    if ('error' in result) return fail(c, result.error, { retryAfter: result.retryAfter })
    if ('pending' in result) return c.json({ status: 'pending' } satisfies z.output<typeof pendingResponse>, 202)
    return c.json(result satisfies z.output<typeof verifyResponse>)
  })
}

function wechatCallbackRoute(publicRoutes: Hono<Env>, auth: AuthService) {
  publicRoutes.get('/auth/wechat/callback', async (c) => {
    c.header('Referrer-Policy', 'no-referrer')
    c.header('Content-Security-Policy', "default-src 'none'; frame-ancestors 'none'")
    const input = validate(c, callbackQuery, c.req.query())
    if (!input.success) return fail(c, 'invalid_callback')
    const final = await auth.wechatCallback(input.data)
    if ('error' in final) return fail(c, final.error)
    return c.html(callbackResponse.options[final.approved ? 0 : 1]!)
  })
}

function accountRoutes(privateRoutes: Hono<Env>, auth: AuthService) {
  privateRoutes.get('/me/identities', async c =>
    c.json(await auth.identities(c.get('account')) satisfies z.output<typeof identitiesResponse>))
  privateRoutes.get('/auth/sessions', async c =>
    c.json(await auth.sessions(c.get('account')) satisfies z.output<typeof sessionsResponse>))

  const { changes } = auth
  privateRoutes.delete('/me/identities/:id', async (c) => {
    const id = validate(c, uuid, c.req.param('id'))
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
    const id = validate(c, uuid, c.req.param('id'))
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

function testControls({ email, sms, wechat, activeState, callbackUrl }: NonNullable<AuthService['controls']>) {
  const controls = new Hono<Env>()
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
      return c.json({ callbackUrl: wechat.callback(state, callbackUrl, result, challenge.expiresAt, subject) })
    })
  }
  return controls
}
