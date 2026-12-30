export function planChecks(forms: string[], due: { form: string | null; status: string }[]) {
  const work = new Map<string, 'recent' | 'full'>()
  for (const { form, status } of due) {
    if (!form || !forms.includes(form)) throw new Error('missing form binding')
    if (status === 'closed') work.set(form, 'full')
    else if (!work.has(form)) work.set(form, 'recent')
  }
  return work
}

// Group fresh closures into shared windows, then reconcile four times per day.
export function nextReview(now: Date, expiresAt?: Date) {
  if (expiresAt) {
    const age = (now.getTime() - expiresAt.getTime()) / 60000
    const minutes = age < 5 ? 5 : age < 15 ? 15 : age < 60 ? 60 : 0
    if (minutes) {
      const width = minutes * 60000
      return new Date((Math.floor(now.getTime() / width) + 1) * width)
    }
  }
  const interval = 6 * 3600_000
  const china = 8 * 3600_000
  return new Date((Math.floor((now.getTime() + china) / interval) + 1) * interval - china)
}
