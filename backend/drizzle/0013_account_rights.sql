CREATE TABLE "notice_receipts" (
	"id" uuid PRIMARY KEY NOT NULL,
	"accountId" uuid NOT NULL,
	"action" text NOT NULL,
	"revision" text NOT NULL,
	"createdAt" timestamp with time zone NOT NULL
);
--> statement-breakpoint
ALTER TABLE "accounts" DROP CONSTRAINT "accounts_status_check";--> statement-breakpoint
ALTER TABLE "notice_receipts" ADD CONSTRAINT "notice_receipts_accountId_accounts_id_fk" FOREIGN KEY ("accountId") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "notice_account_idx" ON "notice_receipts" USING btree ("accountId","createdAt");--> statement-breakpoint
ALTER TABLE "accounts" ADD CONSTRAINT "accounts_status_check" CHECK ("accounts"."status" in ('active', 'legacy_pending', 'merged', 'suspended', 'closed'));