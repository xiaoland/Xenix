CREATE TABLE "login_devices" (
	"device" text PRIMARY KEY NOT NULL,
	"accountId" uuid NOT NULL,
	"boundAt" timestamp with time zone NOT NULL
);
--> statement-breakpoint
CREATE TABLE "registration_policy" (
	"id" boolean PRIMARY KEY DEFAULT true NOT NULL,
	"emailDomains" text[],
	"singleAccountPerDevice" boolean DEFAULT false NOT NULL,
	CONSTRAINT "registration_policy_singleton" CHECK ("registration_policy"."id")
);
--> statement-breakpoint
CREATE TABLE "signup_claims" (
	"identityKey" text PRIMARY KEY NOT NULL,
	"device" text,
	"accountId" uuid NOT NULL,
	"createdAt" timestamp with time zone NOT NULL,
	CONSTRAINT "signup_claims_device_unique" UNIQUE("device")
);
--> statement-breakpoint
ALTER TABLE "sessions" ADD COLUMN "device" text;--> statement-breakpoint
ALTER TABLE "login_devices" ADD CONSTRAINT "login_devices_accountId_accounts_id_fk" FOREIGN KEY ("accountId") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "signup_claims" ADD CONSTRAINT "signup_claims_accountId_accounts_id_fk" FOREIGN KEY ("accountId") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "login_devices_owner_idx" ON "login_devices" USING btree ("accountId");