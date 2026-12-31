import type { z } from 'zod'
import type { responseEventRequest } from '../contract'
import { sql } from 'drizzle-orm'
import type { Tariff } from './gateway-pricing'
import type { Action, Channel, Fact, OrderView, Quote, RefundFact } from './payments'
import {
  bigserial, boolean, check, index, integer, jsonb, numeric, pgEnum, pgTable, primaryKey,
  text, timestamp, unique, uniqueIndex, uuid, type AnyPgColumn,
} from 'drizzle-orm/pg-core'

const credits = () => numeric({ precision: 16, scale: 6, mode: 'number' })
const time = () => timestamp({ withTimezone: true })
export const identityKind = pgEnum('identity_kind', ['email', 'sms', 'wechat'])
export const challengePurpose = pgEnum('challenge_purpose', ['login', 'bind', 'reauth'])
export const creditBucket = pgEnum('credit_bucket', ['free', 'purchase', 'subscription', 'opening'])
export const aiOperation = pgEnum('ai_operation', ['chat', 'embedding', 'title', 'transcription'])
export const aiState = pgEnum('ai_state', ['reserved', 'settled', 'released'])

export const accounts = pgTable('accounts', {
  id: uuid().defaultRandom().primaryKey(),
  email: text().unique(), // Legacy claim address. Verified addresses live in identities.
  passwordHash: text(),
  createdAt: time().defaultNow().notNull(),
  status: text({ enum: ['active', 'legacy_pending', 'merged', 'suspended', 'closed'] }).default('active').notNull(),
  mergedInto: uuid().references((): AnyPgColumn => accounts.id),
  legacyCheckoutAt: time(),
}, (t) => [
  check('accounts_status_check', sql`${t.status} in ('active', 'legacy_pending', 'merged', 'suspended', 'closed')`),
  check('accounts_merge_destination_check', sql`(${t.status} = 'merged') = (${t.mergedInto} is not null)`),
])

type ResponseEvent = z.infer<typeof responseEventRequest>
export const responseEvents = pgTable('response_events', {
  accountId: uuid().notNull().references(() => accounts.id),
  eventId: uuid().notNull(),
  turnId: uuid().notNull(),
  createdAt: time().notNull(),
  elapsedMs: numeric({ mode: 'number' }).notNull(),
  notice: text().notNull(),
  action: text().$type<ResponseEvent['action']>().notNull(),
  response: jsonb().$type<ResponseEvent['response']>(),
}, t => [
  primaryKey({ columns: [t.accountId, t.eventId] }),
  index('response_events_expiry').on(t.createdAt),
  index('response_events_turn').on(t.accountId, t.turnId),
])

// Client-reported notice revision at successful sign-in or order creation. Older clients omit it.
export const noticeReceipts = pgTable('notice_receipts', {
  id: uuid().primaryKey(),
  accountId: uuid().notNull().references(() => accounts.id),
  action: text({ enum: ['login', 'order'] }).notNull(),
  revision: text().notNull(),
  createdAt: time().notNull(),
}, (t) => [index('notice_account_idx').on(t.accountId, t.createdAt)])

export const identities = pgTable('identities', {
  id: uuid().defaultRandom().primaryKey(),
  accountId: uuid().notNull().references(() => accounts.id),
  kind: identityKind().notNull(),
  namespace: text().notNull(),
  subject: text().notNull(),
  verifiedAt: time().notNull(),
  removedAt: time(),
}, (t) => [
  uniqueIndex('identities_active_subject_idx').on(t.kind, t.namespace, t.subject).where(sql`${t.removedAt} is null`),
  index('identities_account_idx').on(t.accountId),
])

export const registrationPolicy = pgTable('registration_policy', {
  id: boolean().default(true).primaryKey(),
  emailDomains: text().array(),
  singleAccountPerDevice: boolean().default(false).notNull(),
}, t => [check('registration_policy_singleton', sql`${t.id}`)])

export const loginDevices = pgTable('login_devices', {
  device: text().primaryKey(),
  accountId: uuid().notNull().references(() => accounts.id),
  boundAt: time().notNull(),
}, t => [index('login_devices_owner_idx').on(t.accountId)])

export const signupClaims = pgTable('signup_claims', {
  identityKey: text().primaryKey(),
  device: text().unique(),
  accountId: uuid().notNull().references(() => accounts.id),
  createdAt: time().notNull(),
})

export const sessions = pgTable('sessions', {
  id: uuid().defaultRandom().notNull().unique(),
  digest: text().primaryKey(),
  device: text(),
  accountId: uuid().notNull().references(() => accounts.id, { onDelete: 'cascade' }),
  createdAt: time().defaultNow().notNull(),
  expiresAt: time().notNull(),
  revokedAt: time(),
}, (t) => [
  index('sessions_account_expiry_idx').on(t.accountId, t.expiresAt),
  index('sessions_expiry_idx').on(t.expiresAt),
])

// Counters outlive short-lived auth challenges. Only aggregate provider calls, never recipients.
export const providerCalls = pgTable('provider_calls', {
  provider: text().notNull(),
  day: text().notNull(),
  attempts: integer().notNull(),
}, t => [primaryKey({ columns: [t.provider, t.day] }), check('provider_calls_positive', sql`${t.attempts} > 0`)])

export const authChallenges = pgTable('auth_challenges', {
  id: uuid().defaultRandom().primaryKey(),
  purpose: challengePurpose().notNull(),
  kind: identityKind().notNull(),
  namespace: text().notNull(),
  subject: text(),
  targetKey: text().notNull(),
  sourceKey: text().notNull(),
  scopeKey: text().notNull(),
  accountId: uuid().references(() => accounts.id),
  sessionId: uuid().references(() => sessions.id),
  identityId: uuid().references(() => identities.id),
  reauthAction: text({ enum: ['unlink_identity', 'revoke_session', 'revoke_all_sessions', 'merge_into', 'accept_merge'] }),
  targetId: uuid(),
  codeDigest: text(),
  stateDigest: text().unique(),
  claimDigest: text(),
  proofDigest: text().unique(),
  proofExpiresAt: time(),
  proofUsedAt: time(),
  delivery: text({ enum: ['pending', 'ready', 'failed'] }).notNull(),
  wechatResult: text({ enum: ['approved', 'denied', 'cancelled'] }),
  callbackUsedAt: time(),
  attempts: integer().notNull().default(0),
  createdAt: time().notNull(),
  retryAt: time().notNull(),
  expiresAt: time().notNull(),
  consumedAt: time(),
}, (t) => [
  index('auth_challenges_source_time_idx').on(t.kind, t.sourceKey, t.createdAt),
  index('auth_challenges_target_time_idx').on(t.kind, t.targetKey, t.createdAt),
  index('auth_challenges_expiry_idx').on(t.expiresAt),
  index('auth_challenges_session_idx').on(t.sessionId),
  check('auth_challenges_attempts_check', sql`${t.attempts} >= 0`),
])

export const wallets = pgTable('wallets', {
  accountId: uuid().primaryKey().references(() => accounts.id),
  createdAt: time().defaultNow().notNull(),
  debt: credits().default(0).notNull(),
}, (t) => [check('wallet_debt_nonnegative', sql`${t.debt} >= 0`)])

export const creditLots = pgTable('credit_lots', {
  id: uuid().defaultRandom().primaryKey(),
  accountId: uuid().notNull().references(() => wallets.accountId),
  bucket: creditBucket().notNull(),
  sourceType: text().notNull(),
  sourceRef: text().notNull(),
  granted: credits().notNull(),
  available: credits().notNull(),
  reserved: credits().notNull().default(0),
  frozen: credits().notNull().default(0),
  spent: credits().notNull().default(0),
  expired: credits().notNull().default(0),
  startsAt: time().notNull(),
  expiresAt: time(),
  createdAt: time().defaultNow().notNull(),
}, (t) => [
  unique('credit_lots_source_unique').on(t.sourceType, t.sourceRef),
  index('credit_lots_account_order_idx').on(t.accountId, t.expiresAt, t.createdAt, t.id),
  index('credit_lots_expiry_idx').on(t.expiresAt).where(sql`${t.available} > 0`),
  check('credit_lots_validity_check', sql`${t.expiresAt} is null or ${t.expiresAt} > ${t.startsAt}`),
  check('credit_lots_conservation_check', sql`
    ${t.granted} > 0 and ${t.available} >= 0 and ${t.reserved} >= 0 and ${t.frozen} >= 0
    and ${t.spent} >= 0 and ${t.expired} >= 0
    and ${t.granted} = ${t.available} + ${t.reserved} + ${t.frozen} + ${t.spent} + ${t.expired}
  `),
])

export const walletCommands = pgTable('wallet_commands', {
  id: uuid().defaultRandom().primaryKey(),
  accountId: uuid().notNull().references(() => wallets.accountId),
  kind: text({ enum: ['grant', 'reserve', 'settle', 'release', 'expire', 'refund_freeze', 'refund_release', 'refund_revoke', 'merge_revoke'] }).notNull(),
  reference: text().notNull(),
  parameters: jsonb().notNull(),
  resultId: uuid(),
  createdAt: time().defaultNow().notNull(),
}, (t) => [unique('wallet_commands_scope_unique').on(t.accountId, t.kind, t.reference)])

export const ledger = pgTable('credit_ledger', {
  reference: text().primaryKey(),
  id: bigserial({ mode: 'bigint' }).notNull().unique(),
  accountId: uuid().notNull().references(() => accounts.id),
  amount: credits().notNull(),
  reason: text().notNull(),
  createdAt: time().defaultNow().notNull(),
  commandId: uuid().references(() => walletCommands.id),
  lotId: uuid().references(() => creditLots.id),
  requestId: text(),
  action: text({ enum: ['legacy', 'opening', 'grant', 'reserve', 'settle', 'release', 'precharge', 'precharge_return', 'expire', 'refund_freeze', 'refund_release', 'refund_revoke', 'merge_revoke'] }).default('legacy').notNull(),
}, (t) => [
  index('credit_ledger_account_page_idx').on(t.accountId, t.id),
  unique('credit_ledger_command_action_lot_unique').on(t.commandId, t.action, t.lotId),
])

export const modelRates = pgTable('model_rates', {
  id: uuid().defaultRandom().primaryKey(),
  model: text().notNull(),
  operation: aiOperation().notNull(),
  version: integer().notNull(),
  effectiveAt: time().notNull(),
  inputPerMillion: integer().notNull(),
  outputPerMillion: integer().notNull(),
}, (t) => [
  unique('model_rates_version_unique').on(t.model, t.operation, t.version),
  unique('model_rates_effective_unique').on(t.model, t.operation, t.effectiveAt),
  check('model_rates_non_negative_check', sql`${t.inputPerMillion} >= 0 and ${t.outputPerMillion} >= 0`),
])

export const creditGrantPolicies = pgTable('credit_grant_policies', {
  id: uuid().defaultRandom().primaryKey(),
  plan: text().notNull(),
  version: integer().notNull(),
  effectiveAt: time().notNull(),
  credits: credits().notNull(),
  expiresAfterSeconds: integer(),
}, (t) => [
  unique('credit_grant_policies_version_unique').on(t.plan, t.version),
  unique('credit_grant_policies_effective_unique').on(t.plan, t.effectiveAt),
  check('credit_grant_policies_values_check', sql`${t.credits} >= 0 and (${t.expiresAfterSeconds} is null or ${t.expiresAfterSeconds} > 0)`),
])

export const aiRequests = pgTable('ai_requests', {
  id: uuid().defaultRandom().primaryKey(),
  accountId: uuid().notNull().references(() => wallets.accountId),
  requestId: text().notNull(),
  model: text().notNull(),
  operation: aiOperation().notNull(),
  rateId: uuid().references(() => modelRates.id),
  turnId: uuid(),
  conversationId: uuid(),
  gatewayTariff: jsonb().$type<Tariff>(),
  gatewayCharge: credits(),
  cachedTokens: integer(),
  audioSeconds: integer(),
  providerRequestId: text(),
  provider: text(),
  providerCost: numeric({ precision: 22, scale: 12 }),
  reconcileUntil: time(),
  // Null identifies legacy holds. New hosted requests debit the wallet before forwarding.
  billingBasis: text({ enum: ['precharge', 'estimated', 'metered'] }),
  held: credits(),
  budget: credits().notNull(),
  finalDraw: boolean().notNull().default(false),
  inputLimit: integer().notNull(),
  outputLimit: integer().notNull(),
  inputPerMillion: integer().notNull(),
  outputPerMillion: integer().notNull(),
  owner: uuid().notNull(),
  deadline: time().notNull(),
  state: aiState().default('reserved').notNull(),
  inputTokens: integer(),
  outputTokens: integer(),
  evidenceAt: time(),
  interrupted: boolean().notNull().default(false),
  outcome: text({ enum: ['completed', 'interrupted', 'model_failed', 'missing_usage', 'invalid_usage', 'deadline'] }),
  charged: credits().notNull().default(0),
  acceptedAt: time().notNull(),
  finishedAt: time(),
}, (t) => [
  unique('ai_requests_account_request_unique').on(t.accountId, t.requestId),
  unique('ai_requests_provider_receipt').on(t.providerRequestId),
  check('ai_requests_held_check', sql`${t.held} is null or ${t.held} between 0 and ${t.budget}`),
  check('ai_requests_audio_check', sql`${t.audioSeconds} is null or (${t.audioSeconds} >= 0 and ${t.operation}::text = 'transcription')`),
  index('ai_requests_recovery_idx').on(t.deadline).where(sql`${t.state} = 'reserved'`),
  index('ai_requests_conversation_idx').on(t.accountId, t.conversationId),
  index('ai_requests_usage_idx').on(t.accountId, t.finishedAt, t.id),
  index('ai_requests_active_account_idx').on(t.accountId).where(sql`${t.state} = 'reserved'`),
  check('ai_requests_charged_check', sql`${t.charged} >= 0 and ${t.charged} <= ${t.budget}`),
  check('ai_requests_gateway_check', sql`
    (${t.rateId} is null) = (${t.gatewayTariff} is not null)
    and (${t.gatewayCharge} is not null) = (${t.gatewayTariff} is not null and ${t.evidenceAt} is not null)
    and (${t.gatewayCharge} is null or ${t.gatewayCharge} between 0 and ${t.budget})
    and (${t.cachedTokens} is null or ${t.cachedTokens} between 0 and ${t.inputTokens})
  `),
  check('ai_requests_finished_check', sql`(${t.state} = 'reserved') = (${t.finishedAt} is null)`),
  check('ai_requests_evidence_check', sql`
    (${t.evidenceAt} is null and ${t.inputTokens} is null and ${t.outputTokens} is null)
    or (${t.evidenceAt} is not null and ${t.inputTokens} is not null and ${t.outputTokens} is not null
      and ${t.inputTokens} between 0 and ${t.inputLimit} and ${t.outputTokens} between 0 and ${t.outputLimit})
  `),
])

export const aiReservationAllocations = pgTable('ai_reservation_allocations', {
  request: uuid().notNull().references(() => aiRequests.id),
  lotId: uuid().notNull().references(() => creditLots.id),
  position: integer().notNull(),
  amount: credits().notNull(),
}, (t) => [
  primaryKey({ columns: [t.request, t.lotId] }),
  unique('ai_reservation_allocations_order_unique').on(t.request, t.position),
  check('ai_reservation_allocations_amount_check', sql`${t.amount} > 0 and ${t.position} >= 0`),
])

export const subscriptions = pgTable('subscriptions', {
  id: text().primaryKey(),
  accountId: uuid().notNull().references(() => accounts.id),
  customerId: text().notNull(),
  status: text().notNull(),
}, (t) => [index('subscriptions_account_idx').on(t.accountId)])

export const products = pgTable('products', {
  id: text().primaryKey(),
  kind: text({ enum: ['pack', 'plan'] }).notNull(),
  name: text().notNull(),
  family: text(),
  active: boolean().notNull(),
}, (t) => [check('products_family_check', sql`(${t.kind} = 'plan') = (${t.family} is not null)`)])

export const quotes = pgTable('product_quotes', {
  id: uuid().defaultRandom().primaryKey(),
  productId: text().notNull().references(() => products.id),
  version: integer().notNull(),
  effectiveAt: time().notNull(),
  amount: integer().notNull(),
  currency: text({ enum: ['CNY'] }).notNull(),
  credits: credits().notNull(),
  validDays: integer(),
}, (t) => [
  unique('quotes_product_version').on(t.productId, t.version),
  unique('quotes_product_effective').on(t.productId, t.effectiveAt),
  check('quotes_values_check', sql`${t.amount} > 0 and ${t.credits} > 0 and ${t.currency} = 'CNY' and ${t.validDays} > 0`),
])

// One payment attempt per immutable order. Its UUID (compact hex on Native) is also out_trade_no.
export const orders = pgTable('orders', {
  id: uuid().defaultRandom().primaryKey(),
  accountId: uuid().notNull().references(() => accounts.id),
  checkoutKey: uuid().notNull(),
  quoteId: uuid().notNull().references(() => quotes.id),
  quote: jsonb().$type<Quote>().notNull(),
  family: text(),
  status: text().$type<OrderView['status']>().notNull(),
  channel: text().$type<Channel>().notNull(),
  merchant: text().notNull(),
  providerId: text(),
  transactionId: text(),
  action: jsonb().$type<Action>(),
  createdAt: time().notNull(),
  expiresAt: time().notNull(),
  paidAt: time(),
  fulfilledAt: time(),
  nextCheck: time().notNull(),
}, (t) => [
  unique('orders_checkout').on(t.accountId, t.checkoutKey),
  unique('orders_transaction').on(t.channel, t.merchant, t.transactionId),
  index('orders_page_idx').on(t.accountId, t.createdAt, t.id),
  index('orders_recovery_idx').on(t.nextCheck).where(sql`${t.status} in ('pending_payment','closing','paid','refund_pending')`),
  check('orders_state_check', sql`
    ${t.status} in ('pending_payment','closing','closed','paid','fulfilled','refund_pending','refunded')
    and (${t.transactionId} is not null) = (${t.status} in ('paid','fulfilled','refund_pending','refunded'))
    and (${t.fulfilledAt} is not null) = (${t.status} in ('fulfilled','refund_pending','refunded'))`),
])

export const refunds = pgTable('refunds', {
  id: uuid().defaultRandom().primaryKey(),
  orderId: uuid().notNull().references(() => orders.id),
  channel: text().$type<Channel>().notNull(),
  merchant: text().notNull(),
  providerRefundId: text(),
  amount: integer().notNull(),
  currency: text({ enum: ['CNY'] }).notNull(),
  status: text({ enum: ['pending', 'succeeded', 'failed'] }).notNull(),
  createdAt: time().notNull(),
  finishedAt: time(),
}, (t) => [
  unique('refunds_external').on(t.channel, t.merchant, t.providerRefundId),
  uniqueIndex('refunds_one_live').on(t.orderId).where(sql`${t.status} <> 'failed'`),
  check('refunds_values_check', sql`${t.amount} > 0 and (${t.finishedAt} is null) = (${t.status} = 'pending')`),
])

// The term is the grant of the plan entitlement. BYOK has no grant in this release.
export const planPeriods = pgTable('plan_periods', {
  orderId: uuid().primaryKey().references(() => orders.id),
  accountId: uuid().notNull().references(() => accounts.id),
  family: text().notNull(),
  name: text().notNull(),
  startsAt: time().notNull(),
  endsAt: time().notNull(),
  status: text({ enum: ['granted', 'frozen', 'revoked'] }).notNull(),
}, (t) => [
  index('plan_periods_family_idx').on(t.accountId, t.family, t.endsAt),
  check('plan_periods_range', sql`${t.startsAt} < ${t.endsAt}`),
])

export const paymentEvents = pgTable('payment_events', {
  id: uuid().defaultRandom().primaryKey(),
  channel: text().$type<Channel>().notNull(),
  merchant: text().notNull(),
  eventId: text().notNull(),
  fact: jsonb().$type<Fact>().notNull(),
  createdAt: time().notNull(),
  processedAt: time(),
}, (t) => [
  unique('payment_events_scope').on(t.channel, t.merchant, t.eventId),
  index('payment_events_pending_idx').on(t.createdAt).where(sql`${t.processedAt} is null`),
])

export const operationsAudit = pgTable('operations_audit', {
  id: uuid().primaryKey(),
  actor: text().notNull(),
  key: uuid().notNull(),
  action: text().notNull(),
  reference: text().notNull(),
  reason: text().notNull(),
  inputHash: text().notNull(),
  before: jsonb(),
  after: jsonb().notNull(),
  result: jsonb().notNull(),
  createdAt: time().notNull(),
}, (t) => [
  unique('operations_command').on(t.actor, t.key),
  index('operations_page_idx').on(t.createdAt, t.id),
])

export const discrepancies = pgTable('reconciliation_items', {
  id: uuid().defaultRandom().primaryKey(),
  channel: text().$type<Channel>().notNull(),
  merchant: text().notNull(),
  kind: text().notNull(),
  reference: text().notNull(),
  fact: jsonb().$type<Fact>(),
  status: text({ enum: ['open', 'resolved'] }).notNull(),
  createdAt: time().notNull(),
}, (t) => [
  unique('reconciliation_scope').on(t.channel, t.merchant, t.kind, t.reference),
  index('reconciliation_page_idx').on(t.createdAt, t.id),
])

// Independent, durable channel state. Only the isolated provider accesses these tables.
export const doubleTrades = pgTable('double_trades', {
  orderId: uuid().primaryKey(),
  status: text({ enum: ['pending', 'paid', 'closed', 'pay_on_close'] }).notNull(),
  transactionId: text().notNull().unique(),
  codeUrl: text().notNull(),
  amount: integer().notNull(),
  currency: text().notNull(),
  changedAt: time().notNull(),
})

export const doubleRefunds = pgTable('double_refunds', {
  refundId: uuid().primaryKey(),
  orderId: uuid().notNull().references(() => doubleTrades.orderId),
  fact: jsonb().$type<RefundFact>().notNull(),
  changedAt: time().notNull(),
}, (t) => [
  uniqueIndex('double_refunds_one_live').on(t.orderId).where(sql`${t.fact}->>'status' <> 'failed'`),
])

// Provider-owned account balances and explicitly key-scoped billing totals are different measures.
export const costSnapshots = pgTable('ai_cost_snapshots', {
  provider: text().notNull(),
  scope: text({ enum: ['account', 'api_key'] }).notNull(),
  period: time().notNull(),
  currency: text().notNull(),
  amount: numeric({ precision: 24, scale: 12 }).notNull(),
  models: text().array(),
  observedAt: time().notNull(),
}, t => [primaryKey({ columns: [t.provider, t.scope, t.period, t.currency] })])
