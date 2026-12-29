import type { Config } from './config'
import type { Database, Transaction } from './db'
import { listIdentities } from './auth-store'

export type Allowlist = Config['AUTH_ALLOWLIST']

export function allowsIdentity(list: Allowlist, { kind, subject }: { kind: string; subject: string | null }) {
  if (!list) return true
  if (!subject || (kind !== 'sms' && kind !== 'email')) return false
  return list.includes(subject) || (kind === 'email' && list.includes(subject.replace(/[+][^@]+@/, '+*@')))
}

export async function allowsAccount(db: Database | Transaction, list: Allowlist, accountId: string) {
  if (!list) return true
  return (await listIdentities(db, accountId)).some(identity => allowsIdentity(list, identity))
}
