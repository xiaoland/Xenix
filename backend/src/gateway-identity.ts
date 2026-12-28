import { sign, verify } from 'hono/jwt'
import { z } from 'zod'
import type { Account } from './accounts'

const audience = 'xenix-inference'
const lifetime = 30 * 60
const claims = z.object({
  sub: z.uuid(), sid: z.uuid(), aud: z.literal(audience), iss: z.string().min(1),
  iat: z.int(), exp: z.int(),
})

export async function issueGatewayAccess(account: Account, issuer: string, privateKey: string, now: Date) {
  const iat = Math.floor(now.getTime() / 1000)
  const exp = iat + lifetime
  const jwt = await sign({ sub: account.id, sid: account.sessionId, aud: audience, iss: issuer, iat, exp }, privateKey, 'RS256')
  return { jwt, expiresAt: exp }
}

export async function gatewayAccount(bearer: string | undefined, issuer: string, publicKey: string): Promise<Account | undefined> {
  if (!bearer?.startsWith('Bearer ') || bearer.length > 2048) return
  try {
    const token = claims.parse(await verify(bearer.slice(7), publicKey, 'RS256'))
    if (token.iss !== issuer || token.exp <= token.iat || token.exp - token.iat > lifetime) return
    return { id: token.sub, sessionId: token.sid }
  } catch {
    return
  }
}
