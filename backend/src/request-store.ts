import { and, eq } from 'drizzle-orm'
import type { z } from 'zod'
import type { aiRequestResponse } from '../contract'
import type { Database } from './db'
import { aiRequests } from './schema'
import type { AIRequest } from './wallet'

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

export async function acceptedRequest(db: Database, accountId: string, id: string) {
  const [request] = await db.select().from(aiRequests).where(and(eq(aiRequests.accountId, accountId), eq(aiRequests.requestId, id)))
  return request
}
