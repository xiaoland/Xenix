CREATE TYPE "public"."ai_operation" AS ENUM('chat', 'embedding');--> statement-breakpoint
CREATE TYPE "public"."ai_state" AS ENUM('reserved', 'settled', 'released');--> statement-breakpoint
CREATE TYPE "public"."challenge_purpose" AS ENUM('login', 'bind', 'reauth');--> statement-breakpoint
CREATE TYPE "public"."credit_bucket" AS ENUM('free', 'purchase', 'subscription', 'opening');--> statement-breakpoint
CREATE TYPE "public"."identity_kind" AS ENUM('email', 'sms', 'wechat');--> statement-breakpoint
CREATE TABLE "ai_requests" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"accountId" uuid NOT NULL,
	"requestId" text NOT NULL,
	"model" text NOT NULL,
	"operation" "ai_operation" NOT NULL,
	"rateId" uuid NOT NULL,
	"budget" integer NOT NULL,
	"inputLimit" integer NOT NULL,
	"outputLimit" integer NOT NULL,
	"inputPerMillion" integer NOT NULL,
	"outputPerMillion" integer NOT NULL,
	"owner" uuid NOT NULL,
	"deadline" timestamp with time zone NOT NULL,
	"state" "ai_state" DEFAULT 'reserved' NOT NULL,
	"inputTokens" integer,
	"outputTokens" integer,
	"evidenceAt" timestamp with time zone,
	"interrupted" boolean DEFAULT false NOT NULL,
	"outcome" text,
	"charged" integer DEFAULT 0 NOT NULL,
	"acceptedAt" timestamp with time zone NOT NULL,
	"finishedAt" timestamp with time zone,
	CONSTRAINT "ai_requests_account_request_unique" UNIQUE("accountId","requestId"),
	CONSTRAINT "ai_requests_charged_check" CHECK ("ai_requests"."charged" >= 0 and "ai_requests"."charged" <= "ai_requests"."budget"),
	CONSTRAINT "ai_requests_finished_check" CHECK (("ai_requests"."state" = 'reserved') = ("ai_requests"."finishedAt" is null)),
	CONSTRAINT "ai_requests_evidence_check" CHECK (
    ("ai_requests"."evidenceAt" is null and "ai_requests"."inputTokens" is null and "ai_requests"."outputTokens" is null)
    or ("ai_requests"."evidenceAt" is not null and "ai_requests"."inputTokens" is not null and "ai_requests"."outputTokens" is not null
      and "ai_requests"."inputTokens" between 0 and "ai_requests"."inputLimit" and "ai_requests"."outputTokens" between 0 and "ai_requests"."outputLimit")
  )
);
--> statement-breakpoint
CREATE TABLE "ai_reservation_allocations" (
	"request" uuid NOT NULL,
	"lotId" uuid NOT NULL,
	"position" integer NOT NULL,
	"amount" integer NOT NULL,
	CONSTRAINT "ai_reservation_allocations_request_lotId_pk" PRIMARY KEY("request","lotId"),
	CONSTRAINT "ai_reservation_allocations_order_unique" UNIQUE("request","position"),
	CONSTRAINT "ai_reservation_allocations_amount_check" CHECK ("ai_reservation_allocations"."amount" > 0 and "ai_reservation_allocations"."position" >= 0)
);
--> statement-breakpoint
CREATE TABLE "auth_challenges" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"purpose" "challenge_purpose" NOT NULL,
	"kind" "identity_kind" NOT NULL,
	"namespace" text NOT NULL,
	"subject" text,
	"targetKey" text NOT NULL,
	"sourceKey" text NOT NULL,
	"scopeKey" text NOT NULL,
	"accountId" uuid,
	"sessionId" uuid,
	"identityId" uuid,
	"reauthAction" text,
	"targetId" uuid,
	"inviteDigest" text,
	"codeDigest" text,
	"stateDigest" text,
	"claimDigest" text,
	"proofDigest" text,
	"proofExpiresAt" timestamp with time zone,
	"proofUsedAt" timestamp with time zone,
	"delivery" text NOT NULL,
	"wechatResult" text,
	"callbackUsedAt" timestamp with time zone,
	"attempts" integer DEFAULT 0 NOT NULL,
	"createdAt" timestamp with time zone NOT NULL,
	"retryAt" timestamp with time zone NOT NULL,
	"expiresAt" timestamp with time zone NOT NULL,
	"consumedAt" timestamp with time zone,
	CONSTRAINT "auth_challenges_stateDigest_unique" UNIQUE("stateDigest"),
	CONSTRAINT "auth_challenges_proofDigest_unique" UNIQUE("proofDigest"),
	CONSTRAINT "auth_challenges_attempts_check" CHECK ("auth_challenges"."attempts" >= 0)
);
--> statement-breakpoint
CREATE TABLE "credit_grant_policies" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"plan" text NOT NULL,
	"version" integer NOT NULL,
	"effectiveAt" timestamp with time zone NOT NULL,
	"credits" integer NOT NULL,
	"expiresAfterSeconds" integer,
	CONSTRAINT "credit_grant_policies_version_unique" UNIQUE("plan","version"),
	CONSTRAINT "credit_grant_policies_effective_unique" UNIQUE("plan","effectiveAt"),
	CONSTRAINT "credit_grant_policies_values_check" CHECK ("credit_grant_policies"."credits" >= 0 and ("credit_grant_policies"."expiresAfterSeconds" is null or "credit_grant_policies"."expiresAfterSeconds" > 0))
);
--> statement-breakpoint
CREATE TABLE "credit_lots" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"accountId" uuid NOT NULL,
	"bucket" "credit_bucket" NOT NULL,
	"sourceType" text NOT NULL,
	"sourceRef" text NOT NULL,
	"granted" integer NOT NULL,
	"available" integer NOT NULL,
	"reserved" integer DEFAULT 0 NOT NULL,
	"frozen" integer DEFAULT 0 NOT NULL,
	"spent" integer DEFAULT 0 NOT NULL,
	"expired" integer DEFAULT 0 NOT NULL,
	"startsAt" timestamp with time zone NOT NULL,
	"expiresAt" timestamp with time zone,
	"createdAt" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "credit_lots_source_unique" UNIQUE("sourceType","sourceRef"),
	CONSTRAINT "credit_lots_validity_check" CHECK ("credit_lots"."expiresAt" is null or "credit_lots"."expiresAt" > "credit_lots"."startsAt"),
	CONSTRAINT "credit_lots_conservation_check" CHECK (
    "credit_lots"."granted" > 0 and "credit_lots"."available" >= 0 and "credit_lots"."reserved" >= 0 and "credit_lots"."frozen" >= 0
    and "credit_lots"."spent" >= 0 and "credit_lots"."expired" >= 0
    and "credit_lots"."granted" = "credit_lots"."available"::bigint + "credit_lots"."reserved" + "credit_lots"."frozen" + "credit_lots"."spent" + "credit_lots"."expired"
  )
);
--> statement-breakpoint
CREATE TABLE "identities" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"accountId" uuid NOT NULL,
	"kind" "identity_kind" NOT NULL,
	"namespace" text NOT NULL,
	"subject" text NOT NULL,
	"verifiedAt" timestamp with time zone NOT NULL,
	"removedAt" timestamp with time zone
);
--> statement-breakpoint
CREATE TABLE "model_rates" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"model" text NOT NULL,
	"operation" "ai_operation" NOT NULL,
	"version" integer NOT NULL,
	"effectiveAt" timestamp with time zone NOT NULL,
	"inputPerMillion" integer NOT NULL,
	"outputPerMillion" integer NOT NULL,
	CONSTRAINT "model_rates_version_unique" UNIQUE("model","operation","version"),
	CONSTRAINT "model_rates_effective_unique" UNIQUE("model","operation","effectiveAt"),
	CONSTRAINT "model_rates_non_negative_check" CHECK ("model_rates"."inputPerMillion" >= 0 and "model_rates"."outputPerMillion" >= 0)
);
--> statement-breakpoint
CREATE TABLE "wallet_commands" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"accountId" uuid NOT NULL,
	"kind" text NOT NULL,
	"reference" text NOT NULL,
	"parameters" jsonb NOT NULL,
	"resultId" uuid,
	"createdAt" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "wallet_commands_scope_unique" UNIQUE("accountId","kind","reference")
);
--> statement-breakpoint
CREATE TABLE "wallets" (
	"accountId" uuid PRIMARY KEY NOT NULL,
	"createdAt" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
ALTER TABLE "accounts" DROP CONSTRAINT "accounts_non_negative_credits";--> statement-breakpoint
DROP INDEX "credit_ledger_account_idx";--> statement-breakpoint
DROP INDEX "sessions_account_idx";--> statement-breakpoint
ALTER TABLE "accounts" ALTER COLUMN "email" DROP NOT NULL;--> statement-breakpoint
ALTER TABLE "accounts" ALTER COLUMN "passwordHash" DROP NOT NULL;--> statement-breakpoint
ALTER TABLE "accounts" ADD COLUMN "status" text DEFAULT 'active' NOT NULL;--> statement-breakpoint
ALTER TABLE "accounts" ADD COLUMN "mergedInto" uuid;--> statement-breakpoint
ALTER TABLE "credit_ledger" ADD COLUMN "id" bigserial NOT NULL;--> statement-breakpoint
ALTER TABLE "credit_ledger" ADD COLUMN "commandId" uuid;--> statement-breakpoint
ALTER TABLE "credit_ledger" ADD COLUMN "lotId" uuid;--> statement-breakpoint
ALTER TABLE "credit_ledger" ADD COLUMN "requestId" text;--> statement-breakpoint
ALTER TABLE "credit_ledger" ADD COLUMN "action" text DEFAULT 'legacy' NOT NULL;--> statement-breakpoint
ALTER TABLE "sessions" ADD COLUMN "id" uuid DEFAULT gen_random_uuid() NOT NULL;--> statement-breakpoint
ALTER TABLE "sessions" ADD COLUMN "createdAt" timestamp with time zone DEFAULT now() NOT NULL;--> statement-breakpoint
ALTER TABLE "sessions" ADD COLUMN "revokedAt" timestamp with time zone;--> statement-breakpoint
ALTER TABLE "sessions" ADD CONSTRAINT "sessions_id_unique" UNIQUE("id");--> statement-breakpoint
ALTER TABLE "ai_requests" ADD CONSTRAINT "ai_requests_accountId_wallets_accountId_fk" FOREIGN KEY ("accountId") REFERENCES "public"."wallets"("accountId") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "ai_requests" ADD CONSTRAINT "ai_requests_rateId_model_rates_id_fk" FOREIGN KEY ("rateId") REFERENCES "public"."model_rates"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "ai_reservation_allocations" ADD CONSTRAINT "ai_reservation_allocations_request_ai_requests_id_fk" FOREIGN KEY ("request") REFERENCES "public"."ai_requests"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "ai_reservation_allocations" ADD CONSTRAINT "ai_reservation_allocations_lotId_credit_lots_id_fk" FOREIGN KEY ("lotId") REFERENCES "public"."credit_lots"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "auth_challenges" ADD CONSTRAINT "auth_challenges_accountId_accounts_id_fk" FOREIGN KEY ("accountId") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "auth_challenges" ADD CONSTRAINT "auth_challenges_sessionId_sessions_id_fk" FOREIGN KEY ("sessionId") REFERENCES "public"."sessions"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "auth_challenges" ADD CONSTRAINT "auth_challenges_identityId_identities_id_fk" FOREIGN KEY ("identityId") REFERENCES "public"."identities"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "credit_lots" ADD CONSTRAINT "credit_lots_accountId_wallets_accountId_fk" FOREIGN KEY ("accountId") REFERENCES "public"."wallets"("accountId") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "identities" ADD CONSTRAINT "identities_accountId_accounts_id_fk" FOREIGN KEY ("accountId") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "wallet_commands" ADD CONSTRAINT "wallet_commands_accountId_wallets_accountId_fk" FOREIGN KEY ("accountId") REFERENCES "public"."wallets"("accountId") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "wallets" ADD CONSTRAINT "wallets_accountId_accounts_id_fk" FOREIGN KEY ("accountId") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "ai_requests_recovery_idx" ON "ai_requests" USING btree ("deadline") WHERE "ai_requests"."state" = 'reserved';--> statement-breakpoint
CREATE INDEX "ai_requests_usage_idx" ON "ai_requests" USING btree ("accountId","finishedAt","id");--> statement-breakpoint
CREATE INDEX "ai_requests_active_account_idx" ON "ai_requests" USING btree ("accountId") WHERE "ai_requests"."state" = 'reserved';--> statement-breakpoint
CREATE INDEX "auth_challenges_source_time_idx" ON "auth_challenges" USING btree ("kind","sourceKey","createdAt");--> statement-breakpoint
CREATE INDEX "auth_challenges_target_time_idx" ON "auth_challenges" USING btree ("kind","targetKey","createdAt");--> statement-breakpoint
CREATE INDEX "auth_challenges_expiry_idx" ON "auth_challenges" USING btree ("expiresAt");--> statement-breakpoint
CREATE INDEX "auth_challenges_session_idx" ON "auth_challenges" USING btree ("sessionId");--> statement-breakpoint
CREATE INDEX "credit_lots_account_order_idx" ON "credit_lots" USING btree ("accountId","expiresAt","createdAt","id");--> statement-breakpoint
CREATE INDEX "credit_lots_expiry_idx" ON "credit_lots" USING btree ("expiresAt") WHERE "credit_lots"."available" > 0;--> statement-breakpoint
CREATE UNIQUE INDEX "identities_active_subject_idx" ON "identities" USING btree ("kind","namespace","subject") WHERE "identities"."removedAt" is null;--> statement-breakpoint
CREATE INDEX "identities_account_idx" ON "identities" USING btree ("accountId");--> statement-breakpoint
ALTER TABLE "accounts" ADD CONSTRAINT "accounts_mergedInto_accounts_id_fk" FOREIGN KEY ("mergedInto") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "credit_ledger" ADD CONSTRAINT "credit_ledger_commandId_wallet_commands_id_fk" FOREIGN KEY ("commandId") REFERENCES "public"."wallet_commands"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "credit_ledger" ADD CONSTRAINT "credit_ledger_lotId_credit_lots_id_fk" FOREIGN KEY ("lotId") REFERENCES "public"."credit_lots"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "credit_ledger_account_page_idx" ON "credit_ledger" USING btree ("accountId","id");--> statement-breakpoint
CREATE INDEX "sessions_account_expiry_idx" ON "sessions" USING btree ("accountId","expiresAt");--> statement-breakpoint
CREATE INDEX "sessions_expiry_idx" ON "sessions" USING btree ("expiresAt");--> statement-breakpoint
UPDATE "accounts" SET "status" = 'legacy_pending';--> statement-breakpoint
UPDATE "sessions" SET "revokedAt" = transaction_timestamp();--> statement-breakpoint
INSERT INTO "wallets" ("accountId") SELECT "id" FROM "accounts";--> statement-breakpoint
INSERT INTO "credit_lots" ("accountId", "bucket", "sourceType", "sourceRef", "granted", "available", "startsAt")
SELECT "id", 'opening', 'legacy_opening', 'legacy-opening:0000:' || "id", "credits", "credits", transaction_timestamp()
FROM "accounts" WHERE "credits" > 0;--> statement-breakpoint
INSERT INTO "wallet_commands" ("accountId", "kind", "reference", "parameters", "resultId")
SELECT "accountId", 'grant', "sourceRef", jsonb_build_object('credits', "granted", 'migration', '0000'), "id"
FROM "credit_lots" WHERE "sourceType" = 'legacy_opening';--> statement-breakpoint
INSERT INTO "credit_ledger" ("reference", "accountId", "amount", "reason", "action", "commandId", "lotId")
SELECT 'opening:0001:' || lots."accountId", lots."accountId", lots."granted", 'legacy_opening', 'opening', commands."id", lots."id"
FROM "credit_lots" lots JOIN "wallet_commands" commands ON commands."resultId" = lots."id"
WHERE lots."sourceType" = 'legacy_opening';--> statement-breakpoint
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM "accounts" a LEFT JOIN "credit_lots" l ON l."accountId" = a."id"
    WHERE COALESCE(l."available", 0) <> a."credits"
  ) THEN
    RAISE EXCEPTION 'Opening credit totals do not match the legacy balances';
  END IF;
END
$$;--> statement-breakpoint
ALTER TABLE "accounts" DROP COLUMN "credits";--> statement-breakpoint
ALTER TABLE "credit_ledger" ADD CONSTRAINT "credit_ledger_id_unique" UNIQUE("id");--> statement-breakpoint
ALTER TABLE "credit_ledger" ADD CONSTRAINT "credit_ledger_command_action_lot_unique" UNIQUE("commandId","action","lotId");--> statement-breakpoint
ALTER TABLE "accounts" ADD CONSTRAINT "accounts_status_check" CHECK ("accounts"."status" in ('active', 'legacy_pending', 'merged'));--> statement-breakpoint
ALTER TABLE "accounts" ADD CONSTRAINT "accounts_merge_destination_check" CHECK (("accounts"."status" = 'merged') = ("accounts"."mergedInto" is not null));
--> statement-breakpoint
CREATE FUNCTION reject_consumer_history_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Consumer history is append-only';
END;
$$;--> statement-breakpoint
CREATE TRIGGER credit_ledger_append_only BEFORE UPDATE OR DELETE ON "credit_ledger"
FOR EACH ROW EXECUTE FUNCTION reject_consumer_history_mutation();--> statement-breakpoint
CREATE TRIGGER model_rates_append_only BEFORE UPDATE OR DELETE ON "model_rates"
FOR EACH ROW EXECUTE FUNCTION reject_consumer_history_mutation();--> statement-breakpoint
CREATE TRIGGER credit_grant_policies_append_only BEFORE UPDATE OR DELETE ON "credit_grant_policies"
FOR EACH ROW EXECUTE FUNCTION reject_consumer_history_mutation();
