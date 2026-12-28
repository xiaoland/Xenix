import 'dotenv/config'
import { z } from 'zod'

const integer = (min: number, max: number) => z.coerce.number().int().min(min).max(max)
const httpUrl = z.url({ protocol: /^https?$/ })
const provider = z.enum(['disabled', 'double']).default('disabled')
export const loopback = (host: string) => ['127.0.0.1', '::1', 'localhost', '[::1]'].includes(host)

const formToken = z.string().regex(/^[A-Za-z0-9_-]{1,128}$/)
const storeOffers = z.string().transform((value) => value.split(',').map(pair => pair.split(':')))
  .pipe(z.array(z.tuple([z.uuid(), formToken])).nonempty())
  .refine(rows => new Set(rows.map(([id]) => id)).size === rows.length &&
    new Set(rows.map(([, form]) => form)).size === rows.length, 'Each quote and form must be unique')

const serviceSchema = z.object({
  NODE_ENV: z.enum(['development', 'test', 'production']).default('production'),
  HOST: z.string().default('127.0.0.1'),
  XENIX_OTLP_TRACES_ENDPOINT: z.literal('http://127.0.0.1:4318/v1/traces').optional(),
  XENIX_ENVIRONMENT: z.string().regex(/^[A-Za-z0-9_-]{1,48}$/).default('local'),
  XENIX_REVISION: z.string().regex(/^[a-f0-9]{8,64}$/).default('00000000'),
  TRUST_LOCAL_PROXY: z.stringbool().default(false),
  PORT: integer(1, 65535).default(8788),
  LEDGER_SERVICE_SECRET: z.string().min(43).optional(),
  BILLING_ROLE: z.string().regex(/^[A-Za-z0-9_-]+$/).optional(),
  BAILIAN_REGION: z.string().regex(/^[a-z0-9-]+$/).optional(),
  BAILIAN_COST_KEY_ID: z.string().regex(/^\d+$/).optional(),
  DEEPSEEK_BALANCE_KEY: z.string().min(1).optional(),
  GATEWAY_SIGNING_KEY: z.string().min(1).optional(),
  AUTH_SECRET: z.string().min(32).optional(),
  AUTH_PUBLIC_ORIGIN: httpUrl.optional(),
  MAILBOX_PUBLIC_KEY: z.string().min(1).optional(),
  MAILBOX_DOMAIN: z.string().regex(/^[a-z0-9.-]+\.test$/).optional(),
  MAILBOX_FILE: z.string().startsWith('/').optional(),
  EMAIL_WORKER_URL: z.url({ protocol: /^https$/ }).optional(),
  EMAIL_RECIPIENT: z.email().optional(),
  EMAIL_WORKER_SECRET: z.string().min(43).optional(),
  EMAIL_PROVIDER: z.enum(['disabled', 'double', 'worker']).default('disabled'),
  SMS_PROVIDER: z.enum(['disabled', 'double', 'pnvs']).default('disabled'),
  SMS_DAILY_LIMIT: integer(0, 2_147_483_647).optional(),
  PNVS_SIGN: z.string().min(1).optional(),
  PNVS_TEMPLATE: z.string().min(1).optional(),
  SMS_RECIPIENT_NAMESPACE: z.string().min(1).optional(),
  PNVS_ROLE: z.string().regex(/^[A-Za-z0-9_-]+$/).optional(),
  SMS_RECIPIENT_MAC: z.string().regex(/^[0-9a-f]{64}$/).optional(),
  WECHAT_LOGIN_PROVIDER: provider,
  WECHAT_PAY_PROVIDER: provider,
  MBD_DAILY_LIMIT: integer(0, 10_000).default(10_000),
  MBD_TOKEN: z.string().regex(/^\S{16,256}$/).optional(),
  MBD_CREATOR: z.string().regex(/^[a-zA-Z0-9_=-]{2,128}$/).optional(),
  MBD_WORK: z.string().regex(/^[a-zA-Z0-9_=-]{2,128}$/).optional(),
  MBD_QUOTE_ID: z.uuid().optional(),
  JINSHUJU_PAID_WEBHOOK_KEY: z.string().regex(/^[A-Za-z0-9_-]{43,128}$/).optional(),
  JINSHUJU_FORM: formToken.optional(),
  JINSHUJU_OFFERS: storeOffers.optional(),
  JINSHUJU_MERCHANT: z.string().trim().min(1).max(128).optional(),
  JINSHUJU_QUOTE_ID: z.uuid().optional(),
  JINSHUJU_POLLING: z.enum(['true', 'false']).default('false'),
  JINSHUJU_ACCEPT_NEW: z.enum(['true', 'false']).default('false'),
  ADMIN_TOKEN: z.string().regex(/^\S{32,}$/).optional(),
  ADMIN_ACTOR: z.string().trim().min(1).max(100).optional(),
  MODEL_API_URL: httpUrl.optional(),
  MODEL_API_KEY: z.string().min(1).optional(),
  GATEWAY_CATALOG_FILE: z.string().min(1).optional(),
  CHAT_MODEL: z.string().min(1).optional(),
  CHAT_CONTEXT_WINDOW: integer(1024, 4_194_304).optional(),
  EMBEDDING_MODEL: z.string().min(1).optional(),
  EMBEDDING_BATCH_SIZE: integer(1, 2_147_483_647).optional(),
  EMBEDDING_DIMENSIONS: integer(1, 65536).optional(),
  EMBEDDING_PROFILE: z.string().min(1).max(128).optional(),
  AI_MAX_INPUT_TOKENS: integer(16, 4_194_304).default(524_288),
  AI_MAX_OUTPUT_TOKENS: integer(1, 2_147_483_647).default(16_384),
  AI_OUTPUT_PARAMETER: z.enum(['max_tokens', 'max_completion_tokens']).default('max_tokens'),
  AI_MAX_CONCURRENT: integer(1, 2_147_483_647).optional(),
  AI_TIMEOUT_MS: integer(100, 600_000).default(120_000),
  AI_DISCONNECT_GRACE_MS: integer(0, 30_000).default(1500),
  WALLET_RECOVERY_INTERVAL_MS: integer(100, 300_000).default(5000),
  STRIPE_SECRET_KEY: z.string().min(1).optional(),
  STRIPE_WEBHOOK_SECRET: z.string().min(1).optional(),
  STRIPE_TOPUP_PRICE: z.string().startsWith('price_').optional(),
  STRIPE_TOPUP_CREDITS: integer(1, 1_000_000).default(100),
  STRIPE_SUBSCRIPTION_PRICE: z.string().startsWith('price_').optional(),
  STRIPE_SUBSCRIPTION_CREDITS: integer(1, 1_000_000).default(1000),
  BILLING_RETURN_URL: httpUrl.optional(),
})

const envSchema = serviceSchema.extend({ DATABASE_URL: z.url() })
export type Config = z.infer<typeof envSchema>
export type ModelConfig = z.infer<typeof serviceSchema>
type ConfigIssue = (path: string, message: string) => void

function validateModels(config: ModelConfig, issue: ConfigIssue) {
  if (config.CHAT_MODEL || config.EMBEDDING_MODEL) {
    for (const key of ['MODEL_API_URL', 'MODEL_API_KEY'] as const) {
      if (config.LEDGER_SERVICE_SECRET) continue
      if (!config[key]) issue(key, 'Required for the model gateway')
    }
  }
  if (config.EMBEDDING_MODEL && !config.EMBEDDING_DIMENSIONS) issue('EMBEDDING_DIMENSIONS', 'Required for embeddings')
  if (config.EMBEDDING_MODEL && !config.EMBEDDING_PROFILE) issue('EMBEDDING_PROFILE', 'Required for embeddings')
}

function validateBilling(config: Config, issue: ConfigIssue) {
  const stripeKeys = [
    'STRIPE_SECRET_KEY', 'STRIPE_WEBHOOK_SECRET', 'STRIPE_TOPUP_PRICE',
    'STRIPE_SUBSCRIPTION_PRICE', 'BILLING_RETURN_URL',
  ] as const
  if (stripeKeys.some((key) => config[key])) {
    for (const key of stripeKeys) if (!config[key]) issue(key, 'Required for billing')
  }
}

function validateLogin(config: Config, issue: ConfigIssue) {
  const mail = config.EMAIL_PROVIDER === 'worker'
  const sms = config.SMS_PROVIDER === 'pnvs'
  if (mail && (!config.EMAIL_WORKER_URL || !config.EMAIL_WORKER_SECRET)) {
    issue('EMAIL_PROVIDER', 'Email delivery requires a worker URL and credential')
  }
  if (sms && (!config.PNVS_ROLE || !config.PNVS_SIGN || !config.PNVS_TEMPLATE || config.SMS_DAILY_LIMIT === undefined)) {
    issue('SMS_PROVIDER', 'PNVS requires role, signature, template and explicit SMS budget')
  }
  if ((sms || mail) && (!config.AUTH_PUBLIC_ORIGIN?.startsWith('https://') || !config.AUTH_SECRET)) {
    issue('AUTH_PUBLIC_ORIGIN', 'Code delivery requires HTTPS and an authentication secret')
  }
  if (Boolean(config.SMS_RECIPIENT_MAC) !== Boolean(config.SMS_RECIPIENT_NAMESPACE)) {
    issue('SMS_RECIPIENT_MAC', 'Recipient digest and namespace must be configured together')
  }
  if ((config.MAILBOX_PUBLIC_KEY || config.MAILBOX_DOMAIN || config.MAILBOX_FILE)
      && (!mail || !config.MAILBOX_PUBLIC_KEY || !config.MAILBOX_FILE || !config.MAILBOX_DOMAIN
          || !config.EMAIL_RECIPIENT || !loopback(config.HOST))) {
    issue('MAILBOX_PUBLIC_KEY', 'A test mailbox requires a restricted worker and a complete local mailbox configuration')
  }
  const double = [config.EMAIL_PROVIDER, config.SMS_PROVIDER, config.WECHAT_LOGIN_PROVIDER].includes('double')
  if (double && (config.NODE_ENV === 'production' || !loopback(config.HOST))) {
    issue('NODE_ENV', 'Login doubles require development or test mode and a loopback listener')
  }
  if (double && !config.AUTH_SECRET) issue('AUTH_SECRET', 'Required for auth providers')
  if (double && config.AUTH_PUBLIC_ORIGIN && !loopback(new URL(config.AUTH_PUBLIC_ORIGIN).hostname)) {
    issue('AUTH_PUBLIC_ORIGIN', 'Login doubles require a loopback origin')
  }
}

const configSchema = envSchema.superRefine((config, ctx) => {
  const issue = (path: string, message: string) => ctx.addIssue({ code: 'custom', path: [path], message })
  if (Boolean(config.ADMIN_TOKEN) !== Boolean(config.ADMIN_ACTOR)) issue('ADMIN_ACTOR', 'Configure operator and token together')
  if (config.WECHAT_PAY_PROVIDER === 'double' && (config.NODE_ENV === 'production' || !loopback(config.HOST))) {
    issue('WECHAT_PAY_PROVIDER', 'Payment doubles require development or test mode and a loopback listener')
  }
  const mbd = [config.MBD_TOKEN, config.MBD_CREATOR, config.MBD_WORK, config.MBD_QUOTE_ID]
  if (mbd.some(Boolean) && (!mbd.every(Boolean) || config.WECHAT_PAY_PROVIDER !== 'disabled'))
    issue('MBD_QUOTE_ID', 'Configure a single MBD work and its quote together, with payment doubles disabled')
  const { JINSHUJU_FORM: form, JINSHUJU_MERCHANT: merchant, JINSHUJU_QUOTE_ID: quote, JINSHUJU_OFFERS: offers } = config
  const polling = config.JINSHUJU_POLLING === 'true'
  if (polling && config.JINSHUJU_PAID_WEBHOOK_KEY)
    issue('JINSHUJU_POLLING', 'The same receipt must not be issued with two different transaction references')
  if (config.JINSHUJU_ACCEPT_NEW === 'true' && !polling && !config.JINSHUJU_PAID_WEBHOOK_KEY)
    issue('JINSHUJU_POLLING', 'Enable polling or the dedicated paid event webhook before accepting orders')
  if (config.JINSHUJU_PAID_WEBHOOK_KEY && (!loopback(config.HOST) || config.JINSHUJU_PAID_WEBHOOK_KEY === config.ADMIN_TOKEN))
    issue('JINSHUJU_PAID_WEBHOOK_KEY', 'Use a separate paid webhook key behind the local reverse proxy')
  if (form || quote || offers || merchant || polling || config.JINSHUJU_PAID_WEBHOOK_KEY || config.JINSHUJU_ACCEPT_NEW === 'true') {
    if (!merchant || !config.ADMIN_ACTOR || (offers ? Boolean(form || quote) : !(form && quote)))
      issue('JINSHUJU_OFFERS', 'Configure one merchant, offline operator and a distinct form for each Jinshuju quote')
  }
  if (config.JINSHUJU_ACCEPT_NEW === 'true' && config.WECHAT_PAY_PROVIDER !== 'disabled')
    issue('JINSHUJU_ACCEPT_NEW', 'Disable test payments when accepting real payments')
  if (config.BAILIAN_COST_KEY_ID && (!config.BILLING_ROLE || !config.BAILIAN_REGION))
    issue('BAILIAN_COST_KEY_ID', 'Model billing requires a role and region')
  validateModels(config, issue)
  validateBilling(config, issue)
  if (config.TRUST_LOCAL_PROXY && !loopback(config.HOST)) {
    issue('TRUST_LOCAL_PROXY', 'A trusted local proxy requires a loopback listener')
  }
  if (config.LEDGER_SERVICE_SECRET && !loopback(config.HOST)) {
    issue('HOST', 'The split ledger service must run behind the local proxy')
  }
  validateLogin(config, issue)
})

export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  const parsed = configSchema.safeParse(env)
  if (!parsed.success) {
    throw new Error(parsed.error.issues.map((issue) => `${issue.path.join('.')}: ${issue.message}`).join('\n'))
  }
  return parsed.data
}

export function loadGatewayConfig(env: NodeJS.ProcessEnv): ModelConfig {
  return serviceSchema.superRefine((value, ctx) => {
    validateModels(value, (key, message) => ctx.addIssue({ code: 'custom', path: [key], message }))
  }).parse(env)
}
