-- Run on the target database as an operator, outside the BI aggregate grants.
-- One row per answer. Keep all branches when the same question is revised repeatedly.
WITH answers AS (
  SELECT * FROM public.response_events WHERE response IS NOT NULL
), actions AS (
  SELECT "accountId", "turnId",
         array_agg(action || ' @' || "elapsedMs" || 'ms' ORDER BY "elapsedMs", "createdAt") AS sequence
  FROM public.response_events GROUP BY 1, 2
), subsequent AS (
  SELECT "accountId", (response->>'previousTurnId')::uuid AS previous,
         array_agg(response->>'prompt' ORDER BY "createdAt") AS questions
  FROM answers WHERE response ? 'previousTurnId' GROUP BY 1, 2
), metering AS (
  SELECT "accountId", "turnId", count(*) AS requests, sum(charged) AS credits,
         array_agg(DISTINCT coalesce("gatewayTariff"->>'model', model)) AS models
  FROM public.ai_requests WHERE "turnId" IS NOT NULL GROUP BY 1, 2
)
SELECT e."createdAt", e."turnId", e.response->>'prompt' AS question,
       e.response->>'answer' AS answer, a.sequence, s.questions AS subsequent_questions,
       e.response->>'format' AS format, e.response->>'tools' AS tools,
       e.response->>'attachments' AS attachments, e.response->>'visible' AS foreground,
       e.response->>'firstActivityMs' AS first_activity_ms, e."elapsedMs" AS duration_ms,
       m.models, m.requests, m.credits
FROM answers e
JOIN actions a USING ("accountId", "turnId")
LEFT JOIN metering m USING ("accountId", "turnId")
LEFT JOIN subsequent s ON s."accountId" = e."accountId" AND s.previous = e."turnId"
ORDER BY e."createdAt" DESC LIMIT 30;
