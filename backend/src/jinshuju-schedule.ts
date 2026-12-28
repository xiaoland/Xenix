export function planChecks(forms: string[], due: { form: string | null; status: string }[]) {
  const work = new Map<string, 'recent' | 'full'>()
  for (const { form, status } of due) {
    if (!form || !forms.includes(form)) throw new Error('missing form binding')
    if (status === 'closed') work.set(form, 'full')
    else if (!work.has(form)) work.set(form, 'recent')
  }
  return work
}

// After checking at closure, share four reconciliation windows (00, 06, 12, 18 in China).
export function nextReview(now: Date) {
  const interval = 6 * 3600_000
  const china = 8 * 3600_000
  return new Date((Math.floor((now.getTime() + china) / interval) + 1) * interval - china)
}
