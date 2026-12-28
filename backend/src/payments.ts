import type { z } from 'zod'
import type { orderResponse, quoteResponse } from '../contract'

export type Quote = z.infer<typeof quoteResponse>
export type OrderView = z.infer<typeof orderResponse>
export type CheckoutChannel = Quote['channels'][number]
export type Channel = CheckoutChannel | 'stripe'
export type Action = NonNullable<OrderView['payment']> | { type: 'redirect'; url: string }
export type PaymentInput = {
  orderId: string; amount: number; currency: string; name: string; expiresAt: Date
}
export type PaymentLookup = { orderId: string; providerId: string | null }
export type RefundInput = {
  orderId: string; transactionId: string; refundId: string; amount: number; currency: string
}
export type PaymentFact = {
  kind: 'payment'; orderId: string; amount: number; currency: string
} & (
  | { status: 'pending'; providerId: string; action: Action | null }
  | { status: 'closed' }
  | { status: 'paid'; transactionId: string; sourceForm?: string }
)
export type RefundFact = RefundInput & {
  kind: 'refund'; providerRefundId: string; status: 'pending' | 'succeeded' | 'failed' | 'abnormal'
}
// A provider-side refund may have no Xenix order/refund metadata. Never allocate a local refund for it.
export type ExternalRefund = Omit<RefundFact, 'kind' | 'orderId' | 'refundId'> & { kind: 'external_refund' }
export type Fact = PaymentFact | RefundFact | ExternalRefund
export type PaymentEvent = { eventId: string; fact: Fact }
export type Lookup<T> = T | 'unknown' | 'missing'

export interface PaymentProvider {
  readonly channel: Channel
  readonly merchant: string
  readonly quoteId?: string
  readonly checkIntervalMs?: number
  createPayment(input: PaymentInput): Promise<Lookup<PaymentFact>>
  queryPayment(input: PaymentLookup): Promise<Lookup<PaymentFact>>
  closePayment(input: PaymentInput & PaymentLookup): Promise<Lookup<PaymentFact>>
  verifyNotification(payload: Buffer, headers: Headers): Promise<PaymentEvent | undefined>
  createRefund(input: RefundInput): Promise<Lookup<RefundFact>>
  queryRefund(input: RefundInput & { providerRefundId: string | null }): Promise<Lookup<RefundFact>>
  readReconciliation(date: string): Promise<Fact[] | 'unknown'>
}

export class InvalidWebhook extends Error {}
