import { allowsAccount, type Allowlist } from './auth-access'
import { allocateHold, creditCost, maxCredit, micro, scale, sumCredits } from './credits'
import { acceptedRequest, overdueRequests, requestById } from './request-store'
import {
  balanceLots, command, currentRate, expiredLots, post, signupPolicy, spendableLots, WalletCommandConflict,
} from './wallet-store'
import { validUsage, type Usage } from './usage'
export type { Usage } from './usage'
import { randomUUID } from 'node:crypto'
import { and, asc, eq, sql } from 'drizzle-orm'
import { lockAccount, lockActiveSession } from './accounts'
import type { Clock } from './clock'
import type { Database, Transaction } from './db'
import { aiRequests, aiReservationAllocations, creditLots, ledger, signupClaims, walletCommands, wallets } from './schema'

type Lot = typeof creditLots.$inferSelect
export type AIRequest = typeof aiRequests.$inferSelect
export type Operation = AIRequest['operation']

export async function createWallet(tx: Transaction, accountId: string) {
  await tx.insert(wallets).values({ accountId })
}

export type Grant = {
  accountId: string
  bucket: Lot['bucket']
  sourceType: string
  sourceRef: string
  credits: number
  startsAt?: Date
  expiresAt?: Date
}

export async function grantCredits(tx: Transaction, grant: Grant, now: Date) {
  const { accountId, bucket, sourceType, sourceRef, credits, startsAt, expiresAt } = grant
  const owner = await lockAccount(tx, accountId)
  if (!owner || owner.status === 'merged') throw new WalletCommandConflict()
  if (credits < 0 || credits > maxCredit || credits !== micro(credits) / scale) throw new WalletCommandConflict()

  // Stripe may retry a delivery fulfilled before the opening balance was migrated.
  if (sourceType === 'stripe') {
    const [legacy] = await tx.select().from(ledger).where(and(eq(ledger.action, 'legacy'), eq(ledger.reference, sourceRef)))
    if (legacy) {
      if (legacy.accountId !== accountId || legacy.amount !== credits) throw new WalletCommandConflict()
      return null
    }
  }
  const record = await command(tx, {
    accountId, kind: 'grant', reference: JSON.stringify([sourceType, sourceRef]),
    parameters: {
      bucket, credits, startsAt: startsAt?.toISOString() ?? null,
      expiresAt: expiresAt?.toISOString() ?? null,
    },
    createdAt: now,
  })
  if (record.resultId) return record.resultId
  if (!credits) return null
  const [lot] = await tx.insert(creditLots).values({
    accountId, bucket, sourceType, sourceRef, granted: credits, available: credits,
    startsAt: startsAt ?? now, expiresAt, createdAt: now,
  }).onConflictDoNothing({ target: [creditLots.sourceType, creditLots.sourceRef] }).returning({ id: creditLots.id })
  if (!lot) throw new WalletCommandConflict()
  await post(tx, { accountId, commandId: record.id, lotId: lot.id, amount: credits, action: 'grant', createdAt: now })
  await repay(tx, accountId, now)
  await tx.update(walletCommands).set({ resultId: lot.id }).where(eq(walletCommands.id, record.id))
  return lot.id
}

export async function grantSignupCredits(tx: Transaction, accountId: string, now: Date, identityKey: string, device?: string) {
  const policy = await signupPolicy(tx, now)
  if (!policy?.credits) return 'disabled'
  const [claim] = await tx.insert(signupClaims).values({ accountId, identityKey, device, createdAt: now })
    .onConflictDoNothing().returning({ accountId: signupClaims.accountId })
  if (!claim) return 'already_claimed'
  await grantCredits(tx, {
    accountId, credits: policy.credits, bucket: 'free', sourceType: 'signup', sourceRef: accountId,
    expiresAt: policy.expiresAfterSeconds ? new Date(now.getTime() + policy.expiresAfterSeconds * 1000) : undefined,
  }, now)
  return 'granted'
}

// The original settlement already posted the uncovered amount. Repayment assigns funds
// to that charge, without charging a second time. All callers hold the account lock.
async function repay(tx: Transaction, accountId: string, now: Date) {
  const [wallet] = await tx.select({ debt: wallets.debt }).from(wallets).where(eq(wallets.accountId, accountId))
  if (!wallet?.debt) return 0
  let debt = wallet.debt
  for (const lot of await spendableLots(tx, accountId, now)) {
    const applied = Math.min(lot.available, debt)
    await tx.update(creditLots).set({
      available: sumCredits(lot.available, -applied), spent: sumCredits(lot.spent, applied),
    }).where(eq(creditLots.id, lot.id))
    debt = sumCredits(debt, -applied)
    if (!debt) break
  }
  if (debt !== wallet.debt) await tx.update(wallets).set({ debt }).where(eq(wallets.accountId, accountId))
  return debt
}

export async function walletBalance(db: Database, accountId: string, now: Date) {
  const lots = await balanceLots(db, accountId, now)
  const emptyBuckets = () => ({ free: 0, purchase: 0, subscription: 0, opening: 0 })
  const buckets = emptyBuckets()
  const validity: { expiresAt: string | null; available: number; buckets: typeof buckets }[] = []
  let available = -(lots[0]?.debt ?? 0)
  for (const lot of lots) {
    if (lot.bucket === null || lot.available === null) continue
    buckets[lot.bucket] = sumCredits(buckets[lot.bucket], lot.available)
    available = sumCredits(available, lot.available)
    // The query puts permanent credits last. Keep the exact boundary shared with settlement.
    const expiresAt = lot.expiresAt?.toISOString() ?? null
    let group = validity.at(-1)
    if (group?.expiresAt !== expiresAt) {
      group = { expiresAt, available: 0, buckets: emptyBuckets() }
      validity.push(group)
    }
    group.available = sumCredits(group.available, lot.available)
    group.buckets[lot.bucket] = sumCredits(group.buckets[lot.bucket], lot.available)
  }
  return { available, buckets, validity, nextExpiryAt: validity[0]?.expiresAt ?? null }
}

type Reserve = {
  allowlist?: Allowlist
  quote?: { tariff: NonNullable<AIRequest['gatewayTariff']>; budget: number; hold?: number; trustAboveCredits?: number }
  accountId: string
  sessionId: string
  requestId: string
  operation: Operation
  inputLimit: number
  outputLimit: number
  leaseMs: number
  turnId?: string
  conversationId?: string
  concurrency?: number
}

export async function reserve(db: Database, input: Reserve, clock: Clock) {
  return db.transaction(async (tx) => {
    const { accountId, sessionId, requestId, operation, inputLimit, outputLimit } = input
    const now = await lockActiveSession(tx, { id: accountId, sessionId }, clock)
    if (!now || !await allowsAccount(tx, input.allowlist, accountId)) return { error: 'session_invalid' } as const
    const existing = await acceptedRequest(tx, accountId, requestId)
    if (existing) {
      const { id, state, charged } = existing
      return {
        replay: { id, requestId, state, charged },
        conflict: operation !== existing.operation || inputLimit !== existing.inputLimit || outputLimit !== existing.outputLimit,
      } as const
    }

    const rate = input.quote ? undefined : await currentRate(tx, operation, now)
    if (!rate && !input.quote) return { error: 'model_unavailable' } as const
    const budget = input.quote?.budget ?? creditCost(rate!, { inputTokens: inputLimit, outputTokens: outputLimit })
    if (budget > maxCredit) return { error: 'model_unavailable' } as const
    // Hosted wallets use the quoted input cost. The model ceiling only validates receipts.
    const prepaid = input.quote?.hold !== undefined
    const hold = input.quote?.hold ?? budget
    if (hold > budget || (budget > 0 && hold <= 0)) return { error: 'invalid_request' } as const
    if (input.concurrency) {
      const rows = await tx.select({ id: aiRequests.id }).from(aiRequests).where(and(
        eq(aiRequests.accountId, accountId), eq(aiRequests.state, 'reserved'))).limit(input.concurrency)
      if (rows.length >= input.concurrency) return { error: 'rate_limited' } as const
    }
    if (hold && await repay(tx, accountId, now)) return { error: 'insufficient_credits' } as const
    const lots = hold ? await spendableLots(tx, accountId, now) : []
    if (hold && !lots.length) return { error: 'insufficient_credits' } as const
    const { allocations, debit, finalDraw } = allocateHold(lots, hold, prepaid, input.quote?.trustAboveCredits ?? 0)
    const deadline = new Date(now.getTime() + input.leaseMs)
    const [request] = await tx.insert(aiRequests).values({
      accountId, requestId, operation, model: input.quote?.tariff.model ?? operation, rateId: rate?.id, budget, inputLimit, outputLimit, finalDraw,
      gatewayTariff: input.quote?.tariff, turnId: input.turnId, conversationId: input.conversationId,
      inputPerMillion: rate?.inputPerMillion ?? 0, outputPerMillion: rate?.outputPerMillion ?? 0, owner: randomUUID(),
      deadline, acceptedAt: now, held: debit, charged: prepaid ? debit : 0,
      billingBasis: prepaid ? 'precharge' : null,
    }).returning()
    const record = await command(tx, {
      accountId, kind: 'reserve', reference: requestId, resultId: request!.id, createdAt: now,
      parameters: { operation, rateId: rate?.id, revision: input.quote?.tariff.revision, budget, inputLimit, outputLimit },
    })
    for (const [position, { lot, amount }] of allocations.entries()) {
      await tx.update(creditLots).set({
        available: sumCredits(lot.available, -amount),
        ...(prepaid ? { spent: sumCredits(lot.spent, amount) } : { reserved: sumCredits(lot.reserved, amount) }),
      })
        .where(eq(creditLots.id, lot.id))
      await tx.insert(aiReservationAllocations).values({ request: request!.id, lotId: lot.id, amount, position })
      await post(tx, { accountId, requestId, commandId: record.id, lotId: lot.id, amount: -amount, action: prepaid ? 'precharge' : 'reserve', createdAt: now })
    }
    return { request: request! } as const
  })
}

export async function recordUsage(db: Database, request: Pick<AIRequest, 'id' | 'accountId' | 'owner' | 'inputLimit' | 'outputLimit'>, usage: Usage, interrupted: boolean, clock: Clock, gatewayCharge?: number, supplier?: { provider?: string; providerCost?: string; estimated?: boolean }) {
  if (!validUsage(request, usage)) throw new WalletCommandConflict()
  return db.transaction(async (tx) => {
    await lockAccount(tx, request.accountId)
    const now = clock()
    const current = await requestById(tx, request.id)
    if (!current || current.owner !== request.owner || current.deadline <= now) return false
    if ((current.operation === 'transcription') !== (usage.audioSeconds !== undefined)) return false
    if (usage.audioSeconds !== undefined && (!Number.isSafeInteger(usage.audioSeconds) || usage.audioSeconds < 0
      || usage.inputTokens !== 0 || usage.outputTokens !== 0)) return false
    if (Boolean(current.gatewayTariff) !== (gatewayCharge !== undefined) || !validUsage(current, usage)) return false
    if (gatewayCharge !== undefined && (gatewayCharge < 0 || gatewayCharge > current.budget
        || micro(gatewayCharge) / scale !== gatewayCharge)) return false
    const billingBasis = current.billingBasis === null ? null : supplier?.estimated ? 'estimated' : 'metered'
    if (current.evidenceAt) {
      if (billingBasis !== current.billingBasis) throw new WalletCommandConflict()
      if (supplier && (current.provider !== (supplier.provider ?? null) ||
          current.providerCost !== (supplier.providerCost ?? null))) throw new WalletCommandConflict()
      if (current.inputTokens !== usage.inputTokens || current.outputTokens !== usage.outputTokens
          || current.audioSeconds !== (usage.audioSeconds ?? null) || current.cachedTokens !== (usage.cachedTokens ?? null) || current.gatewayCharge !== (gatewayCharge ?? null)
          || current.interrupted !== interrupted) throw new WalletCommandConflict()
      return true
    }
    if (current.state !== 'reserved') return false
    await tx.update(aiRequests).set({
      ...usage, provider: supplier?.provider, providerCost: supplier?.providerCost,
      billingBasis, gatewayCharge, interrupted, evidenceAt: now,
    }).where(eq(aiRequests.id, request.id))
    return true
  })
}

type Failure = 'model_failed' | 'missing_usage' | 'invalid_usage' | 'deadline'
export async function finish(db: Database, request: Pick<AIRequest, 'id' | 'accountId' | 'owner'>, clock: Clock, failure?: Failure, recovery = false) {
  return db.transaction(async (tx) => {
    await lockAccount(tx, request.accountId)
    const now = clock()
    const current = await requestById(tx, request.id)
    if (!current || current.state !== 'reserved') return current
    if (recovery ? current.deadline > now : current.owner !== request.owner || current.deadline <= now) return
    const { accountId, requestId } = current
    const prepaid = current.billingBasis !== null
    // An unacknowledged gateway crash leaves the original debit in place. An explicit
    // failure instead returns it. Never invent provider usage from an amount in credits.
    const keep = recovery && current.billingBasis === 'precharge' && current.charged > 0
    const settled = current.evidenceAt !== null || keep
    const charged = keep ? current.charged : !settled ? 0 : current.gatewayTariff ? current.gatewayCharge!
      : creditCost(current, { inputTokens: current.inputTokens!, outputTokens: current.outputTokens! })
    const outcome = keep ? 'deadline' : settled ? current.interrupted ? 'interrupted' : 'completed' : failure ?? 'deadline'
    const record = await command(tx, {
      accountId, kind: settled ? 'settle' : 'release', reference: requestId, resultId: current.id,
      parameters: { outcome, charged, inputTokens: current.inputTokens, outputTokens: current.outputTokens }, createdAt: now,
    })
    const allocations = await tx.select({ lot: creditLots, amount: aiReservationAllocations.amount })
      .from(aiReservationAllocations).innerJoin(creditLots, eq(creditLots.id, aiReservationAllocations.lotId))
      .where(eq(aiReservationAllocations.request, current.id)).orderBy(asc(aiReservationAllocations.position))
    let remaining = charged
    for (const { lot, amount } of allocations) {
      const spent = Math.min(remaining, amount)
      const unused = sumCredits(amount, -spent)
      const expired = lot.expiresAt && lot.expiresAt <= now ? unused : 0
      remaining = sumCredits(remaining, -spent)
      if (prepaid && !unused) continue
      await tx.update(creditLots).set({
        ...(prepaid ? { spent: sumCredits(lot.spent, -unused) } : {
          reserved: sumCredits(lot.reserved, -amount), spent: sumCredits(lot.spent, spent),
        }),
        expired: sumCredits(lot.expired, expired), available: sumCredits(lot.available, unused, -expired),
      }).where(eq(creditLots.id, lot.id))
      const entry = { accountId, requestId, commandId: record.id, lotId: lot.id, createdAt: now }
      if (spent && !prepaid) await post(tx, { ...entry, action: 'settle', amount: -spent })
      if (unused) await post(tx, { ...entry, action: prepaid ? 'precharge_return' : 'release', amount: unused })
      if (expired) await post(tx, { ...entry, action: 'expire', amount: -expired })
    }
    if (remaining) {
      if (!current.finalDraw && !prepaid && current.held == null) throw new WalletCommandConflict()
      await tx.update(wallets).set({ debt: sql`${wallets.debt} + ${remaining}` }).where(eq(wallets.accountId, accountId))
      await post(tx, { accountId, requestId, commandId: record.id, createdAt: now, action: 'settle', amount: -remaining })
    }
    await repay(tx, accountId, now)
    const [result] = await tx.update(aiRequests).set({
      state: settled ? 'settled' : 'released', outcome, charged, finishedAt: now,
    }).where(eq(aiRequests.id, current.id)).returning()
    return result
  })
}

export async function recoverWallets(db: Database, clock: Clock) {
  const now = clock()
  for (const request of await overdueRequests(db, now)) await finish(db, request, clock, 'deadline', true)

  for (const candidate of await expiredLots(db, now)) {
    await db.transaction(async (tx) => {
      await lockAccount(tx, candidate.accountId)
      const [lot] = await tx.select().from(creditLots).where(eq(creditLots.id, candidate.id))
      if (!lot?.available || !lot.expiresAt || lot.expiresAt > clock()) return
      const record = await command(tx, {
        accountId: lot.accountId, kind: 'expire', reference: lot.id, parameters: { amount: lot.available },
        resultId: lot.id, createdAt: now,
      })
      await post(tx, {
        accountId: lot.accountId, commandId: record.id, lotId: lot.id, amount: -lot.available,
        action: 'expire', createdAt: now,
      })
      await tx.update(creditLots).set({ available: 0, expired: sql`${creditLots.expired} + ${lot.available}` })
        .where(eq(creditLots.id, lot.id))
    })
  }
}

/** Called with the account locked, in the transaction changing the order/merge state. */
export async function moveCredits(tx: Transaction, lot: Lot,
  kind: 'refund_freeze' | 'refund_release' | 'refund_revoke' | 'merge_revoke', reference: string, now: Date,
) {
  const { accountId, id: lotId } = lot
  const fromFrozen = kind === 'refund_release' || kind === 'refund_revoke'
  const amount = fromFrozen ? lot.frozen : lot.available
  if (!amount || (kind !== 'merge_revoke' && sumCredits(amount, lot.spent) !== lot.granted)) throw new WalletCommandConflict()
  const record = await command(tx, {
    accountId, kind, reference, parameters: { lotId, amount }, createdAt: now,
  })
  if (record.resultId) return
  const releaseExpired = kind === 'refund_release' && lot.expiresAt && lot.expiresAt <= now
  const available = kind === 'refund_release' && !releaseExpired ? amount : 0
  const frozen = kind === 'refund_freeze' ? amount : 0
  await tx.update(creditLots).set({ available, frozen, expired: sumCredits(lot.expired, amount, -available, -frozen) })
    .where(eq(creditLots.id, lotId))
  const entry = { accountId, lotId, commandId: record.id, createdAt: now }
  await post(tx, { ...entry, action: kind, amount: kind === 'refund_release' ? amount : -amount })
  if (releaseExpired) await post(tx, { ...entry, action: 'expire', amount: -amount })
  if (available) await repay(tx, accountId, now)
  await tx.update(walletCommands).set({ resultId: lotId }).where(eq(walletCommands.id, record.id))
}
