import { createHmac } from 'node:crypto'
import { z } from 'zod'
import { challengeRequest, type ErrorCode } from '../contract'
import type { AuthProviders } from './auth-providers'
import type { Config } from './config'
import type { Database } from './db'
import { authChallenges } from './schema'
import type { Clock } from './clock'

export type Challenge = typeof authChallenges.$inferSelect
export type ChallengeInput = z.infer<typeof challengeRequest>
export type Target = Pick<Challenge, 'kind' | 'namespace' | 'subject'>
export type Scope = Pick<Challenge, 'reauthAction' | 'targetId'>
export type Sign = (kind: string, value: string) => string
export const rejected = (error: ErrorCode, retryAfter?: number) => ({ error, retryAfter } as const)

export function signer(config: Config): Sign {
  return (kind, value) => createHmac('sha256', config.AUTH_SECRET!).update(JSON.stringify([kind, value])).digest('hex')
}

export type AuthContext = { db: Database; config: Config; providers: AuthProviders; clock: Clock; sign: Sign }
