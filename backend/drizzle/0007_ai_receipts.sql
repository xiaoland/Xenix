ALTER TYPE "public"."ai_operation" ADD VALUE 'title';--> statement-breakpoint
ALTER TYPE "public"."ai_operation" ADD VALUE 'transcription';--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "audioSeconds" integer;--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "providerRequestId" text;--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "reconcileUntil" timestamp with time zone;--> statement-breakpoint
ALTER TABLE "ai_requests" ADD COLUMN "held" numeric(16, 6);--> statement-breakpoint
ALTER TABLE "ai_requests" ADD CONSTRAINT "ai_requests_provider_receipt" UNIQUE("providerRequestId");--> statement-breakpoint
ALTER TABLE "ai_requests" ADD CONSTRAINT "ai_requests_held_check" CHECK ("ai_requests"."held" is null or "ai_requests"."held" between 0 and "ai_requests"."budget");--> statement-breakpoint
ALTER TABLE "ai_requests" ADD CONSTRAINT "ai_requests_audio_check" CHECK ("ai_requests"."audioSeconds" is null or ("ai_requests"."audioSeconds" >= 0 and "ai_requests"."operation"::text = 'transcription'));