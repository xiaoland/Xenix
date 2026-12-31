-- Run as the database owner. Only daily aggregates are granted to the BI login.
BEGIN;
CREATE SCHEMA IF NOT EXISTS xenix_bi;
REVOKE ALL ON SCHEMA xenix_bi FROM PUBLIC;

-- Only explicitly recorded legacy account IDs. Never infer test traffic from a login address.
CREATE TABLE IF NOT EXISTS xenix_bi.automation_sources (
    source_type text NOT NULL CHECK (source_type IN ('mailbox','fixture')),
    digest bytea NOT NULL CHECK (octet_length(digest)=32),
    PRIMARY KEY (source_type, digest)
);

CREATE OR REPLACE VIEW xenix_bi.activation WITH (security_barrier = true) AS
WITH automated AS (
    SELECT a.id AS "accountId" FROM public.accounts a
    JOIN xenix_bi.automation_sources s ON s.source_type='fixture'
      AND s.digest=sha256(convert_to(a.id::text, 'UTF8'))
), first_chat AS (
    SELECT "accountId", min("finishedAt") AS activated FROM public.ai_requests
    WHERE operation = 'chat' AND state = 'settled' AND outcome = 'completed' GROUP BY 1
), first_payment AS (
    SELECT "accountId", min("paidAt") AS purchased FROM public.orders
    WHERE "paidAt" IS NOT NULL GROUP BY 1
)
SELECT (a."createdAt" AT TIME ZONE 'Asia/Shanghai')::date AS signup_day,
       count(*) FILTER (WHERE t."accountId" IS NULL) AS accounts,
       count(*) FILTER (WHERE t."accountId" IS NULL AND c.activated < a."createdAt" + interval '24 hours') AS activated_24h,
       count(p.purchased) FILTER (WHERE t."accountId" IS NULL) AS ever_paid,
       count(t."accountId") AS automated_accounts
FROM public.accounts a LEFT JOIN first_chat c ON a.id=c."accountId"
LEFT JOIN first_payment p ON a.id=p."accountId"
LEFT JOIN automated t ON a.id=t."accountId"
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
       sum(coalesce("providerCost", (("inputTokens"-coalesce("cachedTokens",0))*("gatewayTariff"->>'input')::numeric +
             coalesce("cachedTokens",0)*("gatewayTariff"->>'cached')::numeric +
             "outputTokens"*("gatewayTariff"->>'output')::numeric + coalesce("audioSeconds" * ("gatewayTariff"->>'perSecond')::numeric * 1000000,0)) / 1000000)) AS known_inference_cost_cny,
       count(*) FILTER (WHERE "gatewayTariff" IS NULL OR "evidenceAt" IS NULL) AS unpriced
FROM public.ai_requests GROUP BY 1,2,3,4,5;
-- No user identifiers leave the aggregate. Never infer individual charges from shared balances.
CREATE OR REPLACE VIEW xenix_bi.ai_reconciliation WITH (security_barrier = true) AS
WITH posted AS (
  SELECT c."resultId" AS operation_id, -sum(l.amount) AS debited
  FROM public.wallet_commands c JOIN public.credit_ledger l ON l."commandId"=c.id
  WHERE c.kind IN ('reserve','settle','release')
    AND l.action IN ('precharge','precharge_return','settle') GROUP BY 1
), expected AS (
  SELECT (a."acceptedAt" AT TIME ZONE 'Asia/Shanghai')::date AS day,
         coalesce(a.provider, a."gatewayTariff"->>'source', 'unknown') AS provider,
         sum(a."providerCost") AS expected_cny,
         array_agg(DISTINCT a.model ORDER BY a.model) FILTER (WHERE a.state='settled') AS requested_models,
         count(*) FILTER (WHERE a.state='settled' AND a."providerCost" IS NULL) AS not_priced,
         count(*) FILTER (WHERE a.state='reserved') AS awaiting_receipt,
         count(*) FILTER (WHERE (a.state='released' AND a.outcome IN ('missing_usage','invalid_usage','deadline'))
           OR (a.state='settled' AND a."billingBasis" IN ('precharge','estimated'))) AS unresolved,
         count(*) FILTER (WHERE a.charged <> coalesce(p.debited,0)
           OR (a.state='settled' AND a."gatewayCharge" IS NOT NULL AND a.charged <> a."gatewayCharge")) AS inconsistent_debits
  FROM public.ai_requests a LEFT JOIN posted p ON p.operation_id=a.id GROUP BY 1,2
), billed AS (
  SELECT (period AT TIME ZONE 'Asia/Shanghai')::date AS day, provider, amount AS billed_cny, models AS reported_models, "observedAt" AS billing_observed_at
  FROM public.ai_cost_snapshots WHERE scope='api_key' AND currency='CNY'
)
SELECT day, provider, expected_cny, billed_cny,
       CASE WHEN day < (now() AT TIME ZONE 'Asia/Shanghai')::date
                 AND requested_models <@ reported_models AND not_priced=0
                 AND awaiting_receipt=0 AND unresolved=0 AND inconsistent_debits=0
            THEN billed_cny - expected_cny END AS difference_cny,
       not_priced, awaiting_receipt, unresolved, inconsistent_debits,
       billing_observed_at, requested_models, reported_models,
       ARRAY(SELECT unnest(requested_models) EXCEPT SELECT unnest(reported_models) ORDER BY 1) AS unconfirmed_models
FROM expected FULL JOIN billed USING (day, provider);

-- Collapse repeat actions before grouping. A copy and a correction may coexist.
CREATE OR REPLACE VIEW xenix_bi.response_patterns WITH (security_barrier = true) AS
WITH turns AS (
    SELECT "accountId", "turnId",
        bool_or(action = 'copied') AS copied,
        bool_or(action = 'interacted') AS interacted,
        bool_or(action = 'opened_work') AS inspected,
        bool_or(action = 'revised') AS revised,
        bool_or(action = 'follow_up') AS continued,
        min("elapsedMs") FILTER (WHERE action = 'copied') AS first_copy_ms
    FROM public.response_events GROUP BY 1, 2
)
SELECT (e."createdAt" AT TIME ZONE 'Asia/Shanghai')::date AS day,
       e.response->>'model' AS model, e.response->>'format' AS format, e.action AS outcome,
       (e.response->>'visible')::boolean AS foreground,
       CASE WHEN length(e.response->>'answer') < 200 THEN 'short'
            WHEN length(e.response->>'answer') < 800 THEN 'medium' ELSE 'long' END AS length_band,
       count(*) AS responses, count(DISTINCT e."accountId") AS accounts,
       count(*) FILTER (WHERE copied) AS copied, count(*) FILTER (WHERE interacted) AS interacted,
       count(*) FILTER (WHERE inspected) AS inspected, count(*) FILTER (WHERE continued) AS continued,
       count(*) FILTER (WHERE revised) AS revised,
       count(*) FILTER (WHERE copied AND revised) AS copied_and_revised,
       percentile_disc(0.5) WITHIN GROUP (ORDER BY e."elapsedMs") AS median_duration_ms,
       percentile_disc(0.5) WITHIN GROUP (ORDER BY first_copy_ms) AS median_copy_ms
FROM public.response_events e JOIN turns USING ("accountId", "turnId")
WHERE e.response IS NOT NULL GROUP BY 1, 2, 3, 4, 5, 6;

-- Operators only. Includes top-ups, grants and unrelated spending. Not a project cost.
CREATE OR REPLACE VIEW xenix_bi.provider_balances WITH (security_barrier = true) AS
SELECT provider, period, currency, amount,
       amount - lag(amount) OVER (PARTITION BY provider,currency ORDER BY period) AS net_change,
       "observedAt" FROM public.ai_cost_snapshots WHERE scope='account';
REVOKE ALL ON ALL TABLES IN SCHEMA xenix_bi FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'xenixbi') THEN
    GRANT USAGE ON SCHEMA xenix_bi TO xenixbi;
    GRANT SELECT ON xenix_bi.activation, xenix_bi.cashflow, xenix_bi.inference, xenix_bi.ai_reconciliation, xenix_bi.response_patterns TO xenixbi;
    REVOKE ALL ON xenix_bi.provider_balances FROM xenixbi;
  END IF;
END $$;
COMMIT;
