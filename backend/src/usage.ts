export type Usage = { inputTokens: number; outputTokens: number; cachedTokens?: number; audioSeconds?: number }

export function validUsage(request: { inputLimit: number; outputLimit: number }, usage: Usage) {
  return Number.isSafeInteger(usage.inputTokens) && Number.isSafeInteger(usage.outputTokens)
    && usage.inputTokens >= 0 && usage.inputTokens <= request.inputLimit
    && usage.outputTokens >= 0 && usage.outputTokens <= request.outputLimit
    && (usage.cachedTokens === undefined || (Number.isSafeInteger(usage.cachedTokens)
      && usage.cachedTokens >= 0 && usage.cachedTokens <= usage.inputTokens))
}
