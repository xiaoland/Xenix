import { and, eq } from 'drizzle-orm'
import { rejected, type Sign, type Target } from './auth-context'
import { findIdentity } from './auth-store'
import { advisoryLock, type Database, type Transaction } from './db'
import { accounts, loginDevices, registrationPolicy } from './schema'

export async function registrationRules(db: Database | Transaction) {
  const [policy] = await db.select().from(registrationPolicy)
  return policy
}

type Policy = Awaited<ReturnType<typeof registrationRules>>

export function loginDevice(policy: Policy, device?: string) {
  if (!policy?.singleAccountPerDevice) return {}
  if (!device || !/^[a-f0-9]{64}$/.test(device)) return rejected('device_required')
  return { device }
}

export function acceptsSignup(policy: Policy, target: Target) {
  const domains = policy?.emailDomains
  return target.kind !== 'email' || !domains || domains.includes(target.subject!.split('@')[1]!)
}

export async function legacyOwner(db: Database | Transaction, target: Target) {
  if (target.kind !== 'email') return
  const [legacy] = await db.select().from(accounts).where(and(
    eq(accounts.email, target.subject!), eq(accounts.status, 'legacy_pending'),
  ))
  return legacy
}

// Save a delivery when signup is unavailable, without locking out existing addresses.
export async function beforeLogin(db: Database, target: Target, device?: string) {
  const policy = await registrationRules(db)
  const check = loginDevice(policy, device)
  if ('error' in check) return check
  if (!acceptsSignup(policy, target) && !(await findIdentity(db, target))[0] && !await legacyOwner(db, target)) {
    return rejected('registration_domain')
  }
}

// The first login has no binding row to lock. Serialize it before creating any account.
export async function lockDevice(tx: Transaction, device: string) {
  await advisoryLock(tx, 'device:' + device)
  const [binding] = await tx.select().from(loginDevices).where(eq(loginDevices.device, device))
  return binding?.accountId
}

// Collapse known aliases for the welcome credit only, never for authentication.
export function signupIdentity(sign: Sign, { kind, namespace, subject }: Target) {
  let key = subject!
  if (kind === 'email') {
    const [local, domain] = key.split('@')
    if (domain === 'gmail.com' || domain === 'outlook.com') {
      const base = local!.split('+')[0]!
      key = (domain === 'gmail.com' ? base.replaceAll('.', '') : base) + '@' + domain
    }
  }
  return sign('signup', JSON.stringify([kind, namespace, key]))
}
