// Read paid orders from the configured merchant and form. Browser rows arrive through a private pipe, never through HTTP.
import { readFileSync } from 'node:fs'
import { and, eq, inArray, lte, or } from 'drizzle-orm'
import { z } from 'zod'
import { startTelemetry } from './telemetry'
import { openDatabase } from './db'
import { Commerce } from './commerce'
import { creditLots, orders, paymentEvents } from './schema'
import { backgroundFailure, errorInfo, trace } from './traces'
import { receipts } from './jinshuju-receipt'
import { nextReview, planChecks } from './jinshuju-schedule'

const scope = { channel: 'jinshuju' as const, merchant: z.string().regex(/^[A-Za-z0-9_-]{1,128}$/).parse(process.env.JINSHUJU_MERCHANT) }
const forms = z.array(z.string().regex(/^[A-Za-z0-9_-]{1,128}$/)).nonempty().parse(process.env.JSJ_FORMS?.split(' '))
const timing = {
  XENIX_ENVIRONMENT: process.env.XENIX_ENVIRONMENT ?? 'local',
  XENIX_REVISION: process.env.XENIX_REVISION!,
  XENIX_OTLP_TRACES_ENDPOINT: z.literal('http://127.0.0.1:4318/v1/traces').optional().parse(process.env.XENIX_OTLP_TRACES_ENDPOINT),
}
async function run(mode: string) {
  if (process.env.JINSHUJU_POLLING !== 'true' || !['due', 'settle', 'verify'].includes(mode)) throw new Error('scope')
  const { db, close } = openDatabase(z.string().min(1).parse(process.env.DATABASE_URL))
  try {
    const now = new Date()
    const merchant = and(eq(orders.merchant, scope.merchant), eq(orders.channel, scope.channel))
    const open = inArray(orders.status, ['pending_payment', 'closing'])
    if (mode === 'due') {
      const due = await db.selectDistinct({ form: orders.providerId, status: orders.status })
        .from(orders).where(and(merchant, or(open, and(eq(orders.status, 'closed'), lte(orders.nextCheck, now)))))
      for (const [form, scan] of planChecks(forms, due)) console.log(form, scan)
      return
    }
    const form = process.env.JSJ_FORM
    if (!form || !forms.includes(form)) throw new Error('unknown form')
    const full = process.argv[3] === 'full'
    const input: unknown = JSON.parse(readFileSync(0, 'utf8'))
    if (mode === 'settle' && !full && z.strictObject({ form: z.literal(form), unchanged: z.literal(true) }).safeParse(input).success) {
      console.log('JSJ settle recent=unchanged')
      return
    }
    const work = await db.select().from(orders).where(and(merchant, eq(orders.providerId, form),
      mode === 'verify' ? eq(orders.status, 'fulfilled') : full ? or(open, eq(orders.status, 'closed')) : open))
    const receiptForOrder = receipts(input, form)
    const service = new Commerce(db, () => new Date(), {})
    const unpaidClosed = new Map<number, string[]>()
    let conflicts = 0
    let checked = 0
    for (const order of work) {
      const started = Date.now()
      const observed = (result: string, error?: unknown, elapsedMs?: number) => trace(timing, order.id, started, {
        stage: 'commerce.receipt', result, detail: error ? { form, mode, error: errorInfo(error) } : { form, mode, elapsedMs },
      })
      let event
      try {
        event = receiptForOrder(order.id, order.quote)
      } catch (error) {
        // A mismatched order must not prevent other independent purchases from settling.
        observed('receipt_conflict', error)
        conflicts++
        continue
      }
      if (!event) {
        if (mode === 'verify') throw new Error('missing')
        if (order.status === 'closed') {
          const at = nextReview(now, order.expiresAt).getTime()
          if (!unpaidClosed.has(at)) unpaidClosed.set(at, [])
          unpaidClosed.get(at)!.push(order.id)
        }
        continue
      }
      if (event.fact.kind !== 'payment' || event.fact.status !== 'paid') throw new Error('status')
      const trade = event.fact.transactionId
      if (mode === 'verify' && order.transactionId !== trade) throw new Error('trade')
      if (mode === 'settle') await service.accept(scope, event)
      const recorded = await db.select({ id: creditLots.id, paid: orders.paidAt, fulfilled: orders.fulfilledAt }).from(orders)
        .innerJoin(creditLots, and(eq(creditLots.accountId, orders.accountId),
          eq(creditLots.sourceType, 'order'), eq(creditLots.sourceRef, order.id), eq(creditLots.bucket, 'purchase')))
        .innerJoin(paymentEvents, and(eq(paymentEvents.channel, scope.channel),
          eq(paymentEvents.merchant, scope.merchant), eq(paymentEvents.eventId, event.eventId)))
        .where(and(eq(orders.id, order.id), eq(orders.status, 'fulfilled'), eq(orders.transactionId, trade)))
      if (recorded.length !== 1) throw new Error('mismatch')
      const { paid, fulfilled } = recorded[0]!
      observed(mode === 'verify' ? 'verified' : 'fulfilled', undefined,
        paid && fulfilled ? fulfilled.getTime() - paid.getTime() : undefined)
      checked++
    }
    for (const [at, ids] of unpaidClosed) {
      await db.update(orders).set({ nextCheck: new Date(at) })
        .where(and(inArray(orders.id, ids), eq(orders.status, 'closed')))
    }
    console.log('JSJ ' + mode + ' checked=' + checked + ' waiting=' + (work.length - checked) + ' conflicts=' + conflicts)
    if (conflicts) process.exitCode = 1
  } finally {
    await close()
  }
}

const shutdown = startTelemetry(timing)
run(process.argv[2] ?? '').catch(error => {
  backgroundFailure(timing, 'commerce.reader', [process.argv[2], process.env.JSJ_FORM, process.argv[3]].filter(Boolean).join(' '), error)
  process.exitCode = 1
}).finally(shutdown)
