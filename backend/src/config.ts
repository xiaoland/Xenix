import 'dotenv/config'
import { z } from 'zod'

const integer = (min: number, max: number) => z.coerce.number().int().min(min).max(max)
const httpUrl = z.url({ protocol: /^https?$/ })
const provider = z.enum(['disabled', 'double']).default('disabled')
export const loopback = (host: string) => ['127.0.0.1', '::1', 'localhost', '[::1]'].includes(host)

const envSchema = z.object({
  DATABASE_URL: z.url(),
  NODE_ENV: z.enum(['development', 'test', 'production']).default('production'),
  HOST: z.string().default('127.0.0.1'),
  PORT: integer(1, 65535).default(8788),
  SIGNUP_INVITE_CODE: z.string().min(12).optional(),
  AUTH_SECRET: z.string().min(32).optional(),
  AUTH_PUBLIC_ORIGIN: httpUrl.optional(),
  EMAIL_PROVIDER: provider,
  SMS_PROVIDER: provider,
  WECHAT_LOGIN_PROVIDER: provider,
  WECHAT_PAY_PROVIDER: provider,
  ADMIN_TOKEN: z.string().regex(/^\S{32,}$/).optional(),
  ADMIN_ACTOR: z.string().trim().min(1).max(100).optional(),
  MODEL_API_URL: httpUrl.optional(),
  MODEL_API_KEY: z.string().min(1).optional(),
  CHAT_MODEL: z.string().min(1).optional(),
  CHAT_CONTEXT_WINDOW: integer(1024, 4_194_304).optional(),
  EMBEDDING_MODEL: z.string().min(1).optional(),
  EMBEDDING_DIMENSIONS: integer(1, 65536).optional(),
  EMBEDDING_PROFILE: z.string().min(1).max(128).optional(),
  AI_MAX_INPUT_TOKENS: integer(16, 4_194_304).default(524_288),
  AI_MAX_OUTPUT_TOKENS: integer(1, 65_536).default(16_384),
  AI_OUTPUT_PARAMETER: z.enum(['max_tokens', 'max_completion_tokens']).default('max_tokens'),
  AI_MAX_CONCURRENT: integer(1, 100).default(4),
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

export type Config = z.infer<typeof envSchema>
type ConfigIssue = (path: string, message: string) => void

function validateModels(config: Config, issue: ConfigIssue) {
  if (config.CHAT_MODEL || config.EMBEDDING_MODEL) {
    for (const key of ['MODEL_API_URL', 'MODEL_API_KEY'] as const) {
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
  validateModels(config, issue)
  validateBilling(config, issue)
  if (!loopback(config.HOST) && !config.SIGNUP_INVITE_CODE) {
    issue('SIGNUP_INVITE_CODE', 'Required on a non-loopback server')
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
