import { createHmac, publicEncrypt, randomBytes } from 'node:crypto'
import { readFile, writeFile } from 'node:fs/promises'
import type { Config } from './config'
import { loopback } from './config'
import { pnvsSms } from './pnvs'
import type { Clock } from './clock'

type Delivery = { subject: string; code: string; challengeId: string; expiresAt: Date }
type DeliveryResult = 'accepted' | 'throttled' | 'unavailable' | 'rejected'
export interface SmsCodeSender { allowed?(phone: string): boolean; send(input: Delivery): Promise<DeliveryResult> }
export interface EmailCodeSender { send(input: Delivery): Promise<DeliveryResult> }

type WechatResult =
  | { result: 'approved'; appId: string; subject: string }
  | { result: 'denied' | 'cancelled' | 'invalid' | 'unavailable' }

export interface WechatLoginProvider {
  appId: string
  authorizeUrl(state: string, callbackUrl: string): string
  exchangeCode(code: string, callbackUrl: string): Promise<WechatResult>
}

class CodeSenderDouble implements SmsCodeSender, EmailCodeSender {
  private outbox = new Map<string, Delivery>()
  result: DeliveryResult | 'timeout' = 'accepted'

  constructor(private clock: Clock) {}

  async send(input: Delivery) {
    for (const [id, delivery] of this.outbox) if (delivery.expiresAt <= this.clock()) this.outbox.delete(id)
    if (this.result === 'timeout') throw new Error('Simulated delivery timeout')
    if (this.result === 'accepted') this.outbox.set(input.challengeId, input)
    return this.result
  }

  read(challengeId: string) {
    const message = this.outbox.get(challengeId)
    if (message && message.expiresAt > this.clock()) {
      return { code: message.code, expiresAt: message.expiresAt.toISOString() }
    }
    this.outbox.delete(challengeId)
  }
}

class WechatLoginDouble implements WechatLoginProvider {
  appId = 'xenix-development-wechat'
  private codes = new Map<string, { result: WechatResult; expiresAt: Date; callbackUrl: string }>()

  constructor(private origin: string, private clock: Clock) {}

  authorizeUrl(state: string) {
    const url = new URL('/__dev/auth/wechat/authorize', this.origin)
    url.searchParams.set('state', state)
    return url.toString()
  }

  callback(state: string, callbackUrl: string, result: 'approved' | 'denied' | 'cancelled' | 'unavailable',
    expiresAt: Date, subject?: string) {
    for (const [code, authorization] of this.codes) if (authorization.expiresAt <= this.clock()) this.codes.delete(code)
    const code = randomBytes(32).toString('base64url')
    this.codes.set(code, {
      result: result === 'approved' ? { result, appId: this.appId, subject: subject! } : { result },
      expiresAt, callbackUrl,
    })
    const url = new URL(callbackUrl)
    url.searchParams.set('state', state)
    url.searchParams.set('code', code)
    return url.toString()
  }

  async exchangeCode(code: string, callbackUrl: string): Promise<WechatResult> {
    const authorization = this.codes.get(code)
    if (!authorization || authorization.expiresAt <= this.clock() || authorization.callbackUrl !== callbackUrl) {
      return { result: 'invalid' }
    }
    this.codes.delete(code)
    return authorization.result
  }
}

export function createAuthProviders(config: Config, clock: Clock) {
  const { EMAIL_PROVIDER, SMS_PROVIDER, WECHAT_LOGIN_PROVIDER, AUTH_PUBLIC_ORIGIN, HOST, PORT, NODE_ENV } = config
  const host = HOST === '::1' ? '[::1]' : HOST
  const origin = AUTH_PUBLIC_ORIGIN ?? `http://${host}:${PORT}`
  const callbackUrl = new URL('/v1/auth/wechat/callback', origin).toString()
  if (SMS_PROVIDER === 'pnvs' || EMAIL_PROVIDER === 'worker') {
    const email: EmailCodeSender | undefined = EMAIL_PROVIDER === 'worker' ? {
      async send({ subject, challengeId, code, expiresAt }) {
        if (config.MAILBOX_DOMAIN && subject.endsWith('@' + config.MAILBOX_DOMAIN)) {
          const payload = Buffer.from(JSON.stringify({ challengeId, subject, code, expiresAt }))
          // A trusted runner can register a one-run inbox under the reserved .test domain.
          // Keys come only from the host. Only a fixed-size hex identifier may select an inbox under the configured prefix.
          const inbox = config.MAILBOX_FILE!
          let file = inbox
          let key: Buffer = Buffer.from(config.MAILBOX_PUBLIC_KEY!, 'base64')
          const name = subject.slice(0, subject.indexOf('@'))
          if (/^qa\+[a-f0-9]{20}$/.test(name)) {
            const path = inbox + '.' + name.slice(3)
            try {
              key = await readFile(path + '.pem')
              file = path
            } catch (error) {
              if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
            }
          }
          const encrypted = publicEncrypt({ key, oaepHash: 'sha256' }, payload)
          await writeFile(file, encrypted, { mode: 0o600 })
          return 'accepted'
        }
        if (config.EMAIL_RECIPIENT && subject !== config.EMAIL_RECIPIENT) return 'rejected'
        const response = await fetch(config.EMAIL_WORKER_URL!, {
          method: 'POST', redirect: 'error', signal: AbortSignal.timeout(10000),
          headers: { Authorization: 'Bearer ' + config.EMAIL_WORKER_SECRET, 'Content-Type': 'application/json' },
          body: JSON.stringify({ to: subject, code }),
        }).catch(() => undefined)
        if (response?.status === 429) return 'throttled'
        return response?.status === 204 ? 'accepted' : 'unavailable'
      },
    } : undefined
    const sms = SMS_PROVIDER === 'pnvs' ? pnvsSms({
      roleName: config.PNVS_ROLE!, signName: config.PNVS_SIGN!, templateCode: config.PNVS_TEMPLATE!,
    }, phone => !config.SMS_RECIPIENT_MAC || createHmac('sha256', config.AUTH_SECRET!)
      .update(config.SMS_RECIPIENT_NAMESPACE + ':' + phone).digest('hex') === config.SMS_RECIPIENT_MAC) : undefined
    return { callbackUrl, email, sms, controls: undefined }
  }
  if (process.env.NODE_ENV === 'production' || NODE_ENV === 'production'
      || !loopback(HOST) || !loopback(new URL(origin).hostname)) {
    return { callbackUrl, controls: undefined }
  }
  const email = EMAIL_PROVIDER === 'double' ? new CodeSenderDouble(clock) : undefined
  const sms = SMS_PROVIDER === 'double' ? new CodeSenderDouble(clock) : undefined
  const wechat = WECHAT_LOGIN_PROVIDER === 'double' ? new WechatLoginDouble(origin, clock) : undefined
  return {
    email: email as EmailCodeSender | undefined, sms: sms as SmsCodeSender | undefined,
    wechat: wechat as WechatLoginProvider | undefined, callbackUrl,
    controls: email || sms || wechat ? { email, sms, wechat } : undefined,
  }
}
export type AuthProviders = ReturnType<typeof createAuthProviders>
