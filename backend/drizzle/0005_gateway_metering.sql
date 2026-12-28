ALTER TABLE "ai_requests" ALTER COLUMN "rateId" DROP NOT NULL;--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "gatewayTariff" jsonb;--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "gatewayCharge" numeric(16, 6);--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "cachedTokens" integer;--> statement-breakpoint
ALTER TABLE "ai_requests" ADD CONSTRAINT "ai_requests_gateway_check" CHECK (
    ("ai_requests"."rateId" is null) = ("ai_requests"."gatewayTariff" is not null)
    and ("ai_requests"."gatewayCharge" is not null) = ("ai_requests"."gatewayTariff" is not null and "ai_requests"."evidenceAt" is not null)
    and ("ai_requests"."gatewayCharge" is null or "ai_requests"."gatewayCharge" between 0 and "ai_requests"."budget")
    and ("ai_requests"."cachedTokens" is null or "ai_requests"."cachedTokens" between 0 and "ai_requests"."inputTokens")
  );