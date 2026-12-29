import { and, asc, eq, lte, sql } from 'drizzle-orm'
import type { z } from 'zod'
import type { aiRequestResponse } from '../contract'
import type { Database, Transaction } from './db'
import { aiRequests } from './schema'

type AIRequest = typeof aiRequests.$inferSelect

export function requestSummary(request: AIRequest): z.output<typeof aiRequestResponse> {
  const { requestId, operation, state, charged, inputTokens, outputTokens, outcome, acceptedAt, finishedAt } = request
  return {
    requestId, operation, model: operation, state, charged,
    ...(request.billingBasis && { billingBasis: request.billingBasis }),
    inputTokens: state === 'settled' && operation !== 'transcription' ? inputTokens : null,
    outputTokens: state === 'settled' && operation !== 'transcription' ? outputTokens : null,
    ...(request.audioSeconds != null && state === 'settled' && { audioSeconds: request.audioSeconds }),
    outcome, acceptedAt: acceptedAt.toISOString(), finishedAt: finishedAt?.toISOString() ?? null,
  }
}

export async function acceptedRequest(db: Database | Transaction, accountId: string, id: string) {
  const [request] = await db.select().from(aiRequests).where(and(eq(aiRequests.accountId, accountId), eq(aiRequests.requestId, id)))
  return request
}

export async function bindReceipt(db: Database, id: string, owner: string, reference: string) {
  const recorded = await db.update(aiRequests).set({ providerRequestId: reference })
    .where(and(eq(aiRequests.id, id), eq(aiRequests.owner, owner), eq(aiRequests.state, 'reserved'),
      eq(aiRequests.operation, 'transcription'), sql`(${aiRequests.providerRequestId} is null or ${aiRequests.providerRequestId} = ${reference})`))
    .returning({ id: aiRequests.id })
  return recorded.length > 0
}

export async function ownedRequest(db: Database, id: string, owner: string) {
  const [row] = await db.select().from(aiRequests).where(and(eq(aiRequests.id, id), eq(aiRequests.owner, owner)))
  return row
}

export async function requestById(tx: Transaction, id: string) {
  const [row] = await tx.select().from(aiRequests).where(eq(aiRequests.id, id))
  return row
}

export function overdueRequests(db: Database, now: Date) {
  return db.select().from(aiRequests)
    .where(and(eq(aiRequests.state, 'reserved'), lte(aiRequests.deadline, now)))
    .orderBy(asc(aiRequests.deadline)).limit(100)
}
