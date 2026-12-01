import 'dotenv/config'
import { z } from 'zod'

const integer = (min: number, max: number) => z.coerce.number().int().min(min).max(max)
const configSchema = z.object({
  DATABASE_URL: z.url(),
  HOST: z.string().default('127.0.0.1'),
  PORT: integer(1, 65535).default(8788),
  FREE_CREDITS: integer(0, 100_000).default(20),
  SIGNUP_INVITE_CODE: z.string().min(12).optional(),
  MODEL_API_URL: z.url({ protocol: /^https?$/ }).optional(),
  MODEL_API_KEY: z.string().min(1).optional(),
  CHAT_MODEL: z.string().min(1).optional(),
  EMBEDDING_MODEL: z.string().min(1).optional(),
  EMBEDDING_DIMENSIONS: integer(1, 65536).optional(),
  STRIPE_SECRET_KEY: z.string().min(1).optional(),
  STRIPE_WEBHOOK_SECRET: z.string().min(1).optional(),
  STRIPE_TOPUP_PRICE: z.string().startsWith('price_').optional(),
  STRIPE_TOPUP_CREDITS: integer(1, 1_000_000).default(100),
  STRIPE_SUBSCRIPTION_PRICE: z.string().startsWith('price_').optional(),
  STRIPE_SUBSCRIPTION_CREDITS: integer(1, 1_000_000).default(1000),
  BILLING_RETURN_URL: z.url({ protocol: /^https?$/ }).optional(),
}).superRefine((config, ctx) => {
  if (config.MODEL_API_URL || config.MODEL_API_KEY || config.CHAT_MODEL || config.EMBEDDING_MODEL) {
    for (const key of ['MODEL_API_URL', 'MODEL_API_KEY', 'CHAT_MODEL'] as const) {
      if (!config[key]) ctx.addIssue({ code: 'custom', path: [key], message: 'Required for the model gateway' })
    }
  }
  if (config.EMBEDDING_MODEL && !config.EMBEDDING_DIMENSIONS) {
    ctx.addIssue({ code: 'custom', path: ['EMBEDDING_DIMENSIONS'], message: 'Required for embeddings' })
  }
  const stripeKeys = [
    'STRIPE_SECRET_KEY', 'STRIPE_WEBHOOK_SECRET', 'STRIPE_TOPUP_PRICE',
    'STRIPE_SUBSCRIPTION_PRICE', 'BILLING_RETURN_URL',
  ] as const
  if (stripeKeys.some((key) => config[key])) {
    for (const key of stripeKeys) {
      if (!config[key]) ctx.addIssue({ code: 'custom', path: [key], message: 'Required for billing' })
    }
  }
  if (config.HOST !== '127.0.0.1' && config.HOST !== '::1' && !config.SIGNUP_INVITE_CODE) {
    ctx.addIssue({ code: 'custom', path: ['SIGNUP_INVITE_CODE'], message: 'Required on a non-loopback server' })
  }
})

export type Config = z.infer<typeof configSchema>

export function loadConfig(): Config {
  const parsed = configSchema.safeParse(process.env)
  if (!parsed.success) {
    throw new Error(parsed.error.issues.map((issue) => `${issue.path.join('.')}: ${issue.message}`).join('\n'))
  }
  return parsed.data
}
