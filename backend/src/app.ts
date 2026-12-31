import { responseRecorder } from './response-events'
import type Stripe from 'stripe'
import { takeCall } from './budget'
import { accountQueries } from './account-queries'
import { createAuthProviders } from './auth-providers'
import { createBilling } from './billing'
import { Commerce } from './commerce'
import { jinshujuStore } from './jinshuju'
import { mbdProvider } from './mbd'
import { wechatDouble } from './wechat'
import { loopback, type Config } from './config'
import { checkDatabase, type Database } from './db'
import type { ConnectionInfo } from './http'
import type { Clock } from './clock'
import { authService } from './auth-service'
import { adminService } from './admin-service'
import { ledgerService } from './ledger-service'
import { privateLedgerRoutes } from './private-ledger'
import { publicRoutes } from './routes'

type Options = { clock?: Clock; connectionInfo?: ConnectionInfo; stripe?: Stripe; mbdFetch?: typeof fetch }

function services(db: Database, config: Config, options: Options) {
  const clock = options.clock ?? (() => new Date())
  const billing = createBilling(db, config, options.stripe)
  const wechat = config.WECHAT_PAY_PROVIDER === 'double' && process.env.NODE_ENV !== 'production'
    && config.NODE_ENV !== 'production' && loopback(config.HOST) ? wechatDouble(db, clock) : undefined
  const commerce = new Commerce(db, clock, {
    wechat: wechat?.provider, stripe: billing?.provider, mbd: mbdProvider(config, () => takeCall(db, 'mbd', config.MBD_DAILY_LIMIT, clock()), options.mbdFetch),
  }, jinshujuStore(config))
  const providers = createAuthProviders(config, clock)
  return {
    clock, config, billing, wechat,
    recordResponse: responseRecorder(db, clock),
    health: () => checkDatabase(db),
    auth: authService({ db, config, providers, clock }),
    account: accountQueries(db, config, clock, Boolean(billing)),
    admin: adminService(commerce, config),
    ledger: ledgerService(db, config, clock),
    commerce,
  }
}

type Wiring = ReturnType<typeof services>
export type Services = Omit<Wiring, 'commerce'> & { commerce: Omit<Commerce, 'db' | 'clock'> }

export function createApp(db: Database, config: Config, options: Options = {}) {
  const api = services(db, config, options)
  return Object.assign(publicRoutes(api, options.connectionInfo), { commerce: api.commerce })
}

export function createPrivateLedger(db: Database, config: Config, clock: Clock, secret: string) {
  return privateLedgerRoutes(ledgerService(db, config, clock), secret, config)
}
