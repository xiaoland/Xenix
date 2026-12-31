CREATE TABLE "response_events" (
	"accountId" uuid NOT NULL,
	"eventId" uuid NOT NULL,
	"turnId" uuid NOT NULL,
	"createdAt" timestamp with time zone NOT NULL,
	"elapsedMs" numeric NOT NULL,
	"notice" text NOT NULL,
	"action" text NOT NULL,
	"response" jsonb,
	CONSTRAINT "response_events_accountId_eventId_pk" PRIMARY KEY("accountId","eventId")
);
--> statement-breakpoint
ALTER TABLE "response_events" ADD CONSTRAINT "response_events_accountId_accounts_id_fk" FOREIGN KEY ("accountId") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "response_events_expiry" ON "response_events" USING btree ("createdAt");--> statement-breakpoint
CREATE INDEX "response_events_turn" ON "response_events" USING btree ("accountId","turnId");