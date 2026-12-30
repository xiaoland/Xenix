import { createHash, randomBytes, scrypt, timingSafeEqual } from 'node:crypto'
import { promisify } from 'node:util'
import { and, eq, gt, isNull } from 'drizzle-orm'
import { bearerHeader } from '../contract'
import type { Clock } from './clock'
import type { Database, Transaction } from './db'
import { accounts, identities, loginDevices, registrationPolicy, sessions } from './schema'

export const opaqueToken = () => randomBytes(32).toString('base64url')
export const digest = (value: string) => createHash('sha256').update(value).digest('hex')

export function matchesSecret(expected: string, submitted: string) {
  return timingSafeEqual(Buffer.from(digest(expected), 'hex'), Buffer.from(digest(submitted), 'hex'))
}

export async function verifyLegacyPassword(password: string, encoded: string | null) {
  const [salt, expected] = encoded?.split(':') ?? []
  if (!salt || !expected || !/^[a-f0-9]{64}$/.test(expected)) return false
  const actual = await promisify(scrypt)(password, salt, 32) as Buffer
  return timingSafeEqual(actual, Buffer.from(expected, 'hex'))
}

export async function issueSession(tx: Transaction, accountId: string, now: Date, device?: string) {
  const token = opaqueToken()
  const expiresAt = new Date(now.getTime() + 7 * 86400_000)
  if (device) await tx.insert(loginDevices).values({ device, accountId, boundAt: now }).onConflictDoNothing()
  await tx.insert(sessions).values({ digest: digest(token), accountId, device, expiresAt, createdAt: now })
  return { status: 'signed_in' as const, accountId, token, expiresAt: expiresAt.toISOString() }
}

export type Account = { id: string; sessionId: string }
export type Identity = { account: Account; reason?: never } | { account?: never; reason: string }

export async function sessionAccount(db: Database, now: Date, authorization?: string, device?: string): Promise<Identity> {
  const bearer = bearerHeader.safeParse(authorization)
  if (!bearer.success) return { reason: authorization ? 'malformed_bearer' : 'missing_bearer' }
  const [session] = await db.select({ id: accounts.id, sessionId: sessions.id, status: accounts.status,
    device: sessions.device, deviceRequired: registrationPolicy.singleAccountPerDevice,
    revokedAt: sessions.revokedAt, expiresAt: sessions.expiresAt })
    .from(sessions).innerJoin(accounts, eq(accounts.id, sessions.accountId))
    .leftJoin(registrationPolicy, eq(registrationPolicy.id, true))
    .where(eq(sessions.digest, digest(bearer.data.slice(7))))
  if (!session) return { reason: 'session_unknown' }
  if (session.revokedAt) return { reason: 'session_revoked' }
  if (session.expiresAt <= now) return { reason: 'session_expired' }
  if (session.deviceRequired && (!session.device || session.device !== device)) return { reason: 'device_mismatch' }
  if (session.status !== 'active') return { reason: 'account_' + session.status }
  return { account: { id: session.id, sessionId: session.sessionId } }
}

export async function lockAccount(tx: Transaction, accountId: string) {
  const [account] = await tx.select().from(accounts).where(eq(accounts.id, accountId)).for('update')
  return account
}

export async function sessionIsActive(tx: Transaction, accountId: string, sessionId: string, now: Date) {
  const [session] = await tx.select({ id: sessions.id }).from(sessions)
    .where(and(eq(sessions.id, sessionId), eq(sessions.accountId, accountId), isNull(sessions.revokedAt), gt(sessions.expiresAt, now)))
  return Boolean(session)
}

/** Recheck the request identity after acquiring the account row lock. The returned
 * time is safe to use for a reservation even if the lock had to wait. */
export async function lockActiveSession(tx: Transaction, account: Account, clock: Clock): Promise<Date | undefined> {
  const owner = await lockAccount(tx, account.id)
  const now = clock()
  if (owner?.status === 'active' && await sessionIsActive(tx, account.id, account.sessionId, now)) return now
}

export const activeIdentities = (accountId: string) => and(eq(identities.accountId, accountId), isNull(identities.removedAt))

export function identitySummary(identity: typeof identities.$inferSelect) {
  const { id, kind, subject, verifiedAt } = identity
  const domain = subject.split('@').at(-1)
  const label = kind === 'email' ? `${subject.slice(0, 1)}***@${domain}`
    : kind === 'sms' ? `+86***${subject.slice(-4)}` : '微信'
  return { id, kind, label, verifiedAt: verifiedAt.toISOString() }
}

export async function verifiedEmail(db: Database, accountId: string) {
  const [record] = await db.select({ email: identities.subject }).from(identities)
    .where(and(activeIdentities(accountId), eq(identities.kind, 'email')))
    .orderBy(identities.verifiedAt, identities.id).limit(1)
  return record?.email
}
