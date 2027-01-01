import { readFile } from 'node:fs/promises'
import { z } from 'zod'
import { chatModelOption, meResponse } from '../contract'
import { verifiedEmail, type Account } from './accounts'
import { planSummary } from './order-store'
import type { Config } from './config'
import type { Database } from './db'
import { issueGatewayAccess } from './gateway-identity'
import type { Clock } from './clock'
import { walletBalance } from './wallet'
import { currentRate } from './wallet-store'
import { completedChatTurns, paymentProfiles as listProfiles } from './account-store'

const modelCatalog = meResponse.pick({
  chatModels: true, chatContextWindow: true, transcription: true, title: true,
}).extend({ choices: z.array(chatModelOption.extend({ model: z.string() })).optional() })

export type ModelAvailability = Pick<Config,
  'LEDGER_SERVICE_SECRET' | 'GATEWAY_SIGNING_KEY' | 'GATEWAY_CATALOG_FILE' | 'AUTH_PUBLIC_ORIGIN' |
  'CHAT_MODEL' | 'CHAT_CONTEXT_WINDOW' | 'EMBEDDING_MODEL' | 'EMBEDDING_DIMENSIONS' | 'EMBEDDING_PROFILE'>

export async function profile(db: Database, config: ModelAvailability, clock: Clock, billingEnabled: boolean, account: Account) {
  const { id } = account
  const now = clock()
  const split = Boolean(config.LEDGER_SERVICE_SECRET)
  const [email, balance, chatRate, embeddingRate, paymentProfiles, planPeriods, gatewayAccess] = await Promise.all([
    verifiedEmail(db, id), walletBalance(db, id, now),
    split || (config.CHAT_MODEL ? currentRate(db, 'chat', now) : undefined),
    split || (config.EMBEDDING_MODEL ? currentRate(db, 'embedding', now) : undefined),
    listProfiles(db, id),
    planSummary(db, id, now),
    split && config.GATEWAY_SIGNING_KEY && config.AUTH_PUBLIC_ORIGIN
      ? issueGatewayAccess(account, config.AUTH_PUBLIC_ORIGIN, Buffer.from(config.GATEWAY_SIGNING_KEY, 'base64').toString(), now)
      : undefined,
  ])
  const catalog = split && config.GATEWAY_CATALOG_FILE
    ? JSON.parse(await readFile(config.GATEWAY_CATALOG_FILE, 'utf8')) : undefined
  // Older gateway revisions published a list of labels without the context window.
  const models = modelCatalog.parse(Array.isArray(catalog) ? { chatModels: catalog } : catalog ?? {})
  const usage = models.choices?.length ? await completedChatTurns(db, id) : new Map<string, number>()
  // Stable sort keeps the published recommendation order on ties. Never change the default route.
  const chatModelOptions = models.choices
    ?.sort((a, b) => (usage.get(b.model) ?? 0) - (usage.get(a.model) ?? 0))
    .map(({ model: _internal, ...option }) => option)
  return {
    id, email: email ?? null, credits: balance.available, gatewayAccess,
    subscription: paymentProfiles.find(({ status }) => ['active', 'trialing'].includes(status))?.status ?? null,
    billing: billingEnabled, billingPortal: billingEnabled && paymentProfiles.length > 0,
    entitlements: { byok: false }, planPeriods,
    chat: Boolean(chatRate),
    chatModels: models.chatModels, chatModelOptions, transcription: models.transcription, title: models.title,
    chatContextWindow: chatRate ? models.chatContextWindow ?? config.CHAT_CONTEXT_WINDOW : undefined,
    embeddingDimensions: embeddingRate ? config.EMBEDDING_DIMENSIONS! : null,
    embeddingProfile: embeddingRate ? config.EMBEDDING_PROFILE! : null,
  } satisfies z.output<typeof meResponse>
}
