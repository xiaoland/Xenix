ALTER TABLE "credit_lots" DROP CONSTRAINT "credit_lots_conservation_check";--> statement-breakpoint
ALTER TABLE "ai_requests" ALTER COLUMN "budget" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "ai_requests" ALTER COLUMN "charged" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "ai_reservation_allocations" ALTER COLUMN "amount" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "credit_grant_policies" ALTER COLUMN "credits" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "credit_lots" ALTER COLUMN "granted" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "credit_lots" ALTER COLUMN "available" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "credit_lots" ALTER COLUMN "reserved" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "credit_lots" ALTER COLUMN "frozen" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "credit_lots" ALTER COLUMN "spent" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "credit_lots" ALTER COLUMN "expired" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "credit_ledger" ALTER COLUMN "amount" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "product_quotes" ALTER COLUMN "credits" SET DATA TYPE numeric(16, 6);--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "finalDraw" boolean DEFAULT false NOT NULL;--> statement-breakpoint
ALTER TABLE "wallets" ADD COLUMN "debt" numeric(16, 6) DEFAULT 0 NOT NULL;--> statement-breakpoint
ALTER TABLE "credit_lots" ADD CONSTRAINT "credit_lots_conservation_check" CHECK (
    "credit_lots"."granted" > 0 and "credit_lots"."available" >= 0 and "credit_lots"."reserved" >= 0 and "credit_lots"."frozen" >= 0
    and "credit_lots"."spent" >= 0 and "credit_lots"."expired" >= 0
    and "credit_lots"."granted" = "credit_lots"."available" + "credit_lots"."reserved" + "credit_lots"."frozen" + "credit_lots"."spent" + "credit_lots"."expired"
  );--> statement-breakpoint
ALTER TABLE "wallets" ADD CONSTRAINT "wallet_debt_nonnegative" CHECK ("wallets"."debt" >= 0);