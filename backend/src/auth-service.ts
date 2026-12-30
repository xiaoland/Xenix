import { allowsAccount } from './auth-access'
import { identitySummary, sessionAccount, type Account, type Identity } from './accounts'
import { accountChanges } from './auth-account'
import { signer, type AuthContext } from './auth-context'
import { issueChallenge } from './auth-issue'
import { listIdentities, listSessions, pendingWechat } from './auth-store'
import { verifyProof, wechatCallback } from './auth-verify'

export function authService({ db, config, providers, clock }: Omit<AuthContext, 'sign'>) {
  const sign = signer(config)
  const auth = { db, config, providers, clock, sign }
  return {
    async identify(authorization?: string, device?: string): Promise<Identity> {
      const identity = await sessionAccount(db, clock(), authorization, device)
      if (identity.account && !await allowsAccount(db, config.AUTH_ALLOWLIST, identity.account.id)) return { reason: 'account_not_listed' }
      return identity
    },
    issue: issueChallenge.bind(null, auth),
    verify: verifyProof.bind(null, auth),
    wechatCallback: wechatCallback.bind(null, auth),
    changes: accountChanges(auth),
    async identities(account: Account) {
      const identities = await listIdentities(db, account.id)
      return { identities: identities.map(identitySummary) }
    },
    async sessions(account: Account) {
      const records = await listSessions(db, account.id, clock())
      return { sessions: records.map(({ id, createdAt, expiresAt }) => ({
        id, createdAt: createdAt.toISOString(), expiresAt: expiresAt.toISOString(), current: id === account.sessionId,
      })) }
    },
    controls: providers.controls && {
      ...providers.controls,
      callbackUrl: providers.callbackUrl,
      activeState: (state: string) => pendingWechat(db, sign('state', state), clock()),
    },
  }
}
export type AuthService = ReturnType<typeof authService>
