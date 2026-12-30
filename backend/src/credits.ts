import type { Usage } from './usage'

export const maxCredit = 2_147_483_647
export const scale = 1_000_000

// PostgreSQL stores six decimal places. Do arithmetic in integer millionths.
export function micro(value: number) {
  const units = Math.round(value * scale)
  if (!Number.isSafeInteger(units)) throw new RangeError('Credit quantity exceeds safe range')
  return units
}

export function sumCredits(...values: number[]) {
  const total = values.reduce((sum, value) => sum + micro(value), 0)
  if (!Number.isSafeInteger(total)) throw new RangeError('Credit total exceeds safe range')
  return total / scale
}

// Round once to the nearest fen, including an exact half fen.
export function unusedPrice(amountFen: number, available: number, granted: number) {
  const units = BigInt(micro(granted))
  return Number((2n * BigInt(amountFen) * BigInt(micro(available)) + units) / (2n * units))
}

export function creditCost(rate: { inputPerMillion: number; outputPerMillion: number }, usage: Usage) {
  const numerator = BigInt(rate.inputPerMillion) * BigInt(usage.inputTokens)
    + BigInt(rate.outputPerMillion) * BigInt(usage.outputTokens)
  return Number(numerator) / scale
}

// Lots arrive in expiration order. Trust waives the initial debit, never the final charge.
export function allocateHold<T extends { available: number }>(lots: T[], hold: number, prepaid: boolean, trust: number) {
  const allocations: { lot: T; amount: number }[] = []
  let debit = 0
  const available = lots.reduce((sum, lot) => sum + micro(lot.available), 0)
  const trusted = prepaid && trust > 0 && available > micro(trust) && available >= micro(hold)
  let remaining = trusted ? 0 : hold
  for (const lot of lots) {
    if (!remaining) break
    const amount = Math.min(lot.available, remaining)
    allocations.push({ lot, amount })
    remaining = sumCredits(remaining, -amount)
    debit = sumCredits(debit, amount)
  }
  return { allocations, debit, finalDraw: debit > 0 && debit < hold }
}
