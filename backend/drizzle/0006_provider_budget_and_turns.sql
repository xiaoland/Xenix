CREATE TABLE "provider_calls" (
	"provider" text NOT NULL,
	"day" text NOT NULL,
	"attempts" integer NOT NULL,
	CONSTRAINT "provider_calls_provider_day_pk" PRIMARY KEY("provider","day"),
	CONSTRAINT "provider_calls_positive" CHECK ("provider_calls"."attempts" > 0)
);
--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "turnId" uuid;