import { createHash, randomBytes, scrypt as derive, timingSafeEqual } from 'node:crypto'
import { promisify } from 'node:util'
import { and, eq, gt, gte, sql } from 'drizzle-orm'
import { z } from 'zod'
import type { Database, Transaction } from './db'
import { accounts, ledger, sessions } from './schema'

const scrypt = promisify(derive)
const dummyHash = '0'.repeat(64)
const maxConcurrentDerivations = 8
let activeDerivations = 0

export const credentials = z.object({
  email: z.string().trim().toLowerCase().pipe(z.email().max(254)),
  password: z.string().min(12).max(256),
  inviteCode: z.string().max(256).optional(),
})

export function digest(value: string) {
  return createHash('sha256').update(value).digest('hex')
}

export function matchesSecret(expected: string, submitted: string) {
  return timingSafeEqual(Buffer.from(digest(expected), 'hex'), Buffer.from(digest(submitted), 'hex'))
}

export class AuthBusy extends Error {}

async function derivePassword(password: string, salt: string) {
  if (activeDerivations === maxConcurrentDerivations) throw new AuthBusy()
  activeDerivations += 1
  try {
    return await scrypt(password, salt, 32) as Buffer
  } finally {
    activeDerivations -= 1
  }
}

export async function hashPassword(password: string) {
  const salt = randomBytes(16).toString('hex')
  return `${salt}:${(await derivePassword(password, salt)).toString('hex')}`
}

export async function verifyPassword(password: string, encoded?: string) {
  const [salt = dummyHash, expected = dummyHash] = (encoded ?? '').split(':')
  const key = await derivePassword(password, salt || dummyHash)
  return timingSafeEqual(key, Buffer.from(expected, 'hex')) && encoded !== undefined
}

export async function issueSession(db: Database | Transaction, accountId: string) {
  const token = randomBytes(32).toString('base64url')
  const expiresAt = new Date(Date.now() + 7 * 86400_000)
  await db.insert(sessions).values({ digest: digest(token), accountId, expiresAt })
  return { token, expiresAt }
}

export async function sessionAccount(db: Database, authorization?: string) {
  const token = /^Bearer ([A-Za-z0-9_-]{43})$/.exec(authorization ?? '')?.[1]
  if (!token) return
  const tokenDigest = digest(token)
  const [session] = await db.select({
    id: accounts.id, email: accounts.email, credits: accounts.credits,
  }).from(sessions).innerJoin(accounts, eq(accounts.id, sessions.accountId))
    .where(and(eq(sessions.digest, tokenDigest), gt(sessions.expiresAt, new Date())))
  return session && { ...session, tokenDigest }
}

export type Account = NonNullable<Awaited<ReturnType<typeof sessionAccount>>>

export async function grantCredits(tx: Transaction, accountId: string, amount: number, reference: string, reason: string) {
  if (!amount) return
  const [record] = await tx.insert(ledger).values({ reference, accountId, amount, reason })
    .onConflictDoNothing().returning({ reference: ledger.reference })
  if (record) {
    await tx.update(accounts).set({ credits: sql`${accounts.credits} + ${amount}` }).where(eq(accounts.id, accountId))
  }
}

export async function reserveCredit(db: Database, accountId: string, reference: string) {
  return db.transaction(async (tx) => {
    const [account] = await tx.update(accounts).set({ credits: sql`${accounts.credits} - 1` })
      .where(and(eq(accounts.id, accountId), gte(accounts.credits, 1))).returning({ id: accounts.id })
    if (!account) return false
    await tx.insert(ledger).values({ reference, accountId, amount: -1, reason: 'model' })
    return true
  })
}
