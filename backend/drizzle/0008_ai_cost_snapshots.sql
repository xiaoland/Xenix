CREATE TABLE "ai_cost_snapshots" (
	"provider" text NOT NULL,
	"scope" text NOT NULL,
	"period" timestamp with time zone NOT NULL,
	"currency" text NOT NULL,
	"amount" numeric(24, 12) NOT NULL,
	"observedAt" timestamp with time zone NOT NULL,
	CONSTRAINT "ai_cost_snapshots_provider_scope_period_currency_pk" PRIMARY KEY("provider","scope","period","currency")
);
--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "provider" text;--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "providerCost" numeric(22, 12);