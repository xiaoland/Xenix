import type { Transaction } from './db'
import { noticeReceipts } from './schema'

export async function recordNotice(tx: Transaction, action: 'login' | 'order', id: string,
  accountId: string, createdAt: Date, revision?: string) {
  // This is presentation metadata, never an authorization proof or a substitute for consent.
  if (revision && /^[a-f0-9]{32}$/.test(revision)) {
    await tx.insert(noticeReceipts).values({ id, action, accountId, createdAt, revision })
  }
}
