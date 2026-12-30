import { sign, verify } from 'hono/jwt'
import { z } from 'zod'
import type { Account, Identity } from './accounts'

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

export async function gatewayAccount(bearer: string | undefined, issuer: string, publicKey: string): Promise<Identity> {
  if (!bearer) return { reason: 'missing_bearer' }
  if (!bearer.startsWith('Bearer ') || bearer.length > 2048) return { reason: 'malformed_bearer' }
  try {
    const parsed = claims.safeParse(await verify(bearer.slice(7), publicKey, 'RS256'))
    if (!parsed.success) return { reason: 'invalid_claims: ' + parsed.error.message }
    const token = parsed.data
    if (token.iss !== issuer) return { reason: 'issuer_mismatch' }
    if (token.exp <= token.iat || token.exp - token.iat > lifetime) return { reason: 'invalid_lifetime' }
    return { account: { id: token.sub, sessionId: token.sid } }
  } catch (error) {
    // Hono includes the entire bearer token in JWT error messages. Its type identifies the failure.
    return { reason: error instanceof Error ? error.name : 'jwt_verification_failed' }
  }
}
