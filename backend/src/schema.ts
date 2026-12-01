import { sql } from 'drizzle-orm'
import { check, index, integer, pgTable, text, timestamp, uuid } from 'drizzle-orm/pg-core'

export const accounts = pgTable('accounts', {
  id: uuid().defaultRandom().primaryKey(),
  email: text().notNull().unique(),
  passwordHash: text().notNull(),
  credits: integer().notNull().default(0),
  createdAt: timestamp({ withTimezone: true }).defaultNow().notNull(),
}, (t) => [check('accounts_non_negative_credits', sql`${t.credits} >= 0`)])

export const sessions = pgTable('sessions', {
  digest: text().primaryKey(),
  accountId: uuid().notNull().references(() => accounts.id, { onDelete: 'cascade' }),
  expiresAt: timestamp({ withTimezone: true }).notNull(),
}, (t) => [index('sessions_account_idx').on(t.accountId)])

export const ledger = pgTable('credit_ledger', {
  reference: text().primaryKey(),
  accountId: uuid().notNull().references(() => accounts.id),
  amount: integer().notNull(),
  reason: text().notNull(),
  createdAt: timestamp({ withTimezone: true }).defaultNow().notNull(),
}, (t) => [index('credit_ledger_account_idx').on(t.accountId)])

export const subscriptions = pgTable('subscriptions', {
  id: text().primaryKey(),
  accountId: uuid().notNull().references(() => accounts.id),
  customerId: text().notNull(),
  status: text().notNull(),
}, (t) => [index('subscriptions_account_idx').on(t.accountId)])
