import { createHash, randomBytes, scrypt, timingSafeEqual } from 'node:crypto'
import { promisify } from 'node:util'
import { and, eq, gt, isNull } from 'drizzle-orm'
import { bearerHeader } from '../contract'
import type { Clock } from './clock'
import type { Database, Transaction } from './db'
import { accounts, identities, sessions } from './schema'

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

export async function issueSession(tx: Transaction, accountId: string, now: Date) {
  const token = opaqueToken()
  const expiresAt = new Date(now.getTime() + 7 * 86400_000)
  await tx.insert(sessions).values({ digest: digest(token), accountId, expiresAt, createdAt: now })
  return { status: 'signed_in' as const, accountId, token, expiresAt: expiresAt.toISOString() }
}

export async function sessionAccount(db: Database, now: Date, authorization?: string) {
  const bearer = bearerHeader.safeParse(authorization)
  if (!bearer.success) return
  const [session] = await db.select({ id: accounts.id, sessionId: sessions.id })
    .from(sessions).innerJoin(accounts, eq(accounts.id, sessions.accountId))
    .where(and(eq(sessions.digest, digest(bearer.data.slice(7))), gt(sessions.expiresAt, now),
      isNull(sessions.revokedAt), eq(accounts.status, 'active')))
  return session
}

export type Account = NonNullable<Awaited<ReturnType<typeof sessionAccount>>>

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
