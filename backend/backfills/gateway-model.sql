-- Run separately from schema migrations. The recorded tariff identifies the exact model.
-- Only correct legacy generic names. Never change tariff, usage, credits or settlement.
WITH batch AS (
    SELECT id FROM ai_requests
    WHERE "gatewayTariff" IS NOT NULL AND model = operation::text
      AND length("gatewayTariff"->>'model') > 0 AND "gatewayTariff"->>'model' <> model
    ORDER BY id LIMIT $1 FOR UPDATE SKIP LOCKED
)
UPDATE ai_requests AS a SET model = a."gatewayTariff"->>'model'
FROM batch WHERE a.id = batch.id;
