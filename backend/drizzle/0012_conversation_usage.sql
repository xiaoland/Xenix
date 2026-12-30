ALTER TABLE "ai_requests" ADD COLUMN "conversationId" uuid;--> statement-breakpoint
CREATE INDEX "ai_requests_conversation_idx" ON "ai_requests" USING btree ("accountId","conversationId");