-- Run as the database owner. Only daily aggregates are granted to the BI login.
BEGIN;
CREATE SCHEMA IF NOT EXISTS xenix_bi;
REVOKE ALL ON SCHEMA xenix_bi FROM PUBLIC;

CREATE OR REPLACE VIEW xenix_bi.activation WITH (security_barrier = true) AS
WITH first_chat AS (
    SELECT "accountId", min("finishedAt") AS activated FROM public.ai_requests
    WHERE operation = 'chat' AND state = 'settled' AND outcome = 'completed' GROUP BY 1
), first_payment AS (
    SELECT "accountId", min("paidAt") AS purchased FROM public.orders
    WHERE "paidAt" IS NOT NULL GROUP BY 1
)
SELECT (a."createdAt" AT TIME ZONE 'Asia/Shanghai')::date AS signup_day,
       count(*) AS accounts,
       count(*) FILTER (WHERE c.activated < a."createdAt" + interval '24 hours') AS activated_24h,
       count(p.purchased) AS ever_paid
FROM public.accounts a LEFT JOIN first_chat c ON a.id=c."accountId"
LEFT JOIN first_payment p ON a.id=p."accountId"
WHERE a.status = 'active'
GROUP BY 1;

CREATE OR REPLACE VIEW xenix_bi.cashflow WITH (security_barrier = true) AS
WITH transactions AS (
    SELECT "paidAt" AS recognized, channel, (quote->>'amount')::bigint AS paid, 0::bigint AS returned
    FROM public.orders WHERE "paidAt" IS NOT NULL
    UNION ALL
    SELECT "finishedAt", channel, 0, amount FROM public.refunds WHERE status='succeeded'
)
SELECT (recognized AT TIME ZONE 'Asia/Shanghai')::date AS day, channel,
       sum(paid) AS paid_fen, sum(returned) AS refunded_fen, sum(paid-returned) AS net_fen
FROM transactions GROUP BY 1,2;

CREATE OR REPLACE VIEW xenix_bi.inference WITH (security_barrier = true) AS
SELECT ("acceptedAt" AT TIME ZONE 'Asia/Shanghai')::date AS day,
       coalesce("gatewayTariff"->>'model', model) AS model, operation, state, outcome,
       count(*) AS requests, count(DISTINCT ("accountId", "turnId")) FILTER (WHERE "turnId" IS NOT NULL) AS turns,
       count(*) FILTER (WHERE "turnId" IS NULL) AS unlinked,
       sum(charged) AS charged_credits,
       sum((("inputTokens"-coalesce("cachedTokens",0))*("gatewayTariff"->>'input')::numeric +
             coalesce("cachedTokens",0)*("gatewayTariff"->>'cached')::numeric +
             "outputTokens"*("gatewayTariff"->>'output')::numeric) / 1000000) AS known_inference_cost_cny,
       count(*) FILTER (WHERE "gatewayTariff" IS NULL OR "evidenceAt" IS NULL) AS unpriced
FROM public.ai_requests GROUP BY 1,2,3,4,5;
REVOKE ALL ON ALL TABLES IN SCHEMA xenix_bi FROM PUBLIC;
COMMIT;
