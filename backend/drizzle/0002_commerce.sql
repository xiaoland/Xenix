CREATE TABLE "reconciliation_items" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"channel" text NOT NULL,
	"merchant" text NOT NULL,
	"kind" text NOT NULL,
	"reference" text NOT NULL,
	"fact" jsonb,
	"status" text NOT NULL,
	"createdAt" timestamp with time zone NOT NULL,
	CONSTRAINT "reconciliation_scope" UNIQUE("channel","merchant","kind","reference")
);
--> statement-breakpoint
CREATE TABLE "double_refunds" (
	"refundId" uuid PRIMARY KEY NOT NULL,
	"orderId" uuid NOT NULL,
	"fact" jsonb NOT NULL,
	"changedAt" timestamp with time zone NOT NULL
);
--> statement-breakpoint
CREATE TABLE "double_trades" (
	"orderId" uuid PRIMARY KEY NOT NULL,
	"status" text NOT NULL,
	"transactionId" text NOT NULL,
	"codeUrl" text NOT NULL,
	"amount" integer NOT NULL,
	"currency" text NOT NULL,
	"changedAt" timestamp with time zone NOT NULL,
	CONSTRAINT "double_trades_transactionId_unique" UNIQUE("transactionId")
);
--> statement-breakpoint
CREATE TABLE "operations_audit" (
	"id" uuid PRIMARY KEY NOT NULL,
	"actor" text NOT NULL,
	"key" uuid NOT NULL,
	"action" text NOT NULL,
	"reference" text NOT NULL,
	"reason" text NOT NULL,
	"inputHash" text NOT NULL,
	"before" jsonb,
	"after" jsonb NOT NULL,
	"result" jsonb NOT NULL,
	"createdAt" timestamp with time zone NOT NULL,
	CONSTRAINT "operations_command" UNIQUE("actor","key")
);
--> statement-breakpoint
CREATE TABLE "orders" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"accountId" uuid NOT NULL,
	"checkoutKey" uuid NOT NULL,
	"quoteId" uuid NOT NULL,
	"quote" jsonb NOT NULL,
	"family" text,
	"status" text NOT NULL,
	"channel" text NOT NULL,
	"merchant" text NOT NULL,
	"providerId" text,
	"transactionId" text,
	"action" jsonb,
	"createdAt" timestamp with time zone NOT NULL,
	"expiresAt" timestamp with time zone NOT NULL,
	"paidAt" timestamp with time zone,
	"fulfilledAt" timestamp with time zone,
	"nextCheck" timestamp with time zone NOT NULL,
	CONSTRAINT "orders_checkout" UNIQUE("accountId","checkoutKey"),
	CONSTRAINT "orders_transaction" UNIQUE("channel","merchant","transactionId"),
	CONSTRAINT "orders_state_check" CHECK (
    "orders"."status" in ('pending_payment','closing','closed','paid','fulfilled','refund_pending','refunded')
    and ("orders"."transactionId" is not null) = ("orders"."status" in ('paid','fulfilled','refund_pending','refunded'))
    and ("orders"."fulfilledAt" is not null) = ("orders"."status" in ('fulfilled','refund_pending','refunded')))
);
--> statement-breakpoint
CREATE TABLE "payment_events" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"channel" text NOT NULL,
	"merchant" text NOT NULL,
	"eventId" text NOT NULL,
	"fact" jsonb NOT NULL,
	"createdAt" timestamp with time zone NOT NULL,
	"processedAt" timestamp with time zone,
	CONSTRAINT "payment_events_scope" UNIQUE("channel","merchant","eventId")
);
--> statement-breakpoint
CREATE TABLE "plan_periods" (
	"orderId" uuid PRIMARY KEY NOT NULL,
	"accountId" uuid NOT NULL,
	"family" text NOT NULL,
	"name" text NOT NULL,
	"startsAt" timestamp with time zone NOT NULL,
	"endsAt" timestamp with time zone NOT NULL,
	"status" text NOT NULL,
	CONSTRAINT "plan_periods_range" CHECK ("plan_periods"."startsAt" < "plan_periods"."endsAt")
);
--> statement-breakpoint
CREATE TABLE "products" (
	"id" text PRIMARY KEY NOT NULL,
	"kind" text NOT NULL,
	"name" text NOT NULL,
	"family" text,
	"active" boolean NOT NULL,
	CONSTRAINT "products_family_check" CHECK (("products"."kind" = 'plan') = ("products"."family" is not null))
);
--> statement-breakpoint
CREATE TABLE "product_quotes" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"productId" text NOT NULL,
	"version" integer NOT NULL,
	"effectiveAt" timestamp with time zone NOT NULL,
	"amount" integer NOT NULL,
	"currency" text NOT NULL,
	"credits" integer NOT NULL,
	"validDays" integer,
	CONSTRAINT "quotes_product_version" UNIQUE("productId","version"),
	CONSTRAINT "quotes_product_effective" UNIQUE("productId","effectiveAt"),
	CONSTRAINT "quotes_values_check" CHECK ("product_quotes"."amount" > 0 and "product_quotes"."credits" > 0 and "product_quotes"."currency" = 'CNY' and "product_quotes"."validDays" > 0)
);
--> statement-breakpoint
CREATE TABLE "refunds" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"orderId" uuid NOT NULL,
	"channel" text NOT NULL,
	"merchant" text NOT NULL,
	"providerRefundId" text,
	"amount" integer NOT NULL,
	"currency" text NOT NULL,
	"status" text NOT NULL,
	"createdAt" timestamp with time zone NOT NULL,
	"finishedAt" timestamp with time zone,
	CONSTRAINT "refunds_external" UNIQUE("channel","merchant","providerRefundId"),
	CONSTRAINT "refunds_values_check" CHECK ("refunds"."amount" > 0 and ("refunds"."finishedAt" is null) = ("refunds"."status" = 'pending'))
);
--> statement-breakpoint
ALTER TABLE "double_refunds" ADD CONSTRAINT "double_refunds_orderId_double_trades_orderId_fk" FOREIGN KEY ("orderId") REFERENCES "public"."double_trades"("orderId") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "orders" ADD CONSTRAINT "orders_accountId_accounts_id_fk" FOREIGN KEY ("accountId") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "orders" ADD CONSTRAINT "orders_quoteId_product_quotes_id_fk" FOREIGN KEY ("quoteId") REFERENCES "public"."product_quotes"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "plan_periods" ADD CONSTRAINT "plan_periods_orderId_orders_id_fk" FOREIGN KEY ("orderId") REFERENCES "public"."orders"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "plan_periods" ADD CONSTRAINT "plan_periods_accountId_accounts_id_fk" FOREIGN KEY ("accountId") REFERENCES "public"."accounts"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "product_quotes" ADD CONSTRAINT "product_quotes_productId_products_id_fk" FOREIGN KEY ("productId") REFERENCES "public"."products"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "refunds" ADD CONSTRAINT "refunds_orderId_orders_id_fk" FOREIGN KEY ("orderId") REFERENCES "public"."orders"("id") ON DELETE no action ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "reconciliation_page_idx" ON "reconciliation_items" USING btree ("createdAt","id");--> statement-breakpoint
CREATE UNIQUE INDEX "double_refunds_one_live" ON "double_refunds" USING btree ("orderId") WHERE "double_refunds"."fact"->>'status' <> 'failed';--> statement-breakpoint
CREATE INDEX "operations_page_idx" ON "operations_audit" USING btree ("createdAt","id");--> statement-breakpoint
CREATE INDEX "orders_page_idx" ON "orders" USING btree ("accountId","createdAt","id");--> statement-breakpoint
CREATE INDEX "orders_recovery_idx" ON "orders" USING btree ("nextCheck") WHERE "orders"."status" in ('pending_payment','closing','paid','refund_pending');--> statement-breakpoint
CREATE INDEX "payment_events_pending_idx" ON "payment_events" USING btree ("createdAt") WHERE "payment_events"."processedAt" is null;--> statement-breakpoint
CREATE INDEX "plan_periods_family_idx" ON "plan_periods" USING btree ("accountId","family","endsAt");--> statement-breakpoint
CREATE UNIQUE INDEX "refunds_one_live" ON "refunds" USING btree ("orderId") WHERE "refunds"."status" <> 'failed';