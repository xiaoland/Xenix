-- Keep privileges and migrations independent. Never publish a transient all-write grant.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM xenix, xenixbackfill, xenixbi;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM xenix, xenixbackfill, xenixbi;
GRANT USAGE ON SCHEMA public TO xenix, xenixbackfill;

GRANT SELECT, INSERT, DELETE ON response_events TO xenix;
GRANT SELECT ON registration_policy TO xenix;
GRANT SELECT, INSERT ON signup_claims TO xenix;
GRANT SELECT, INSERT, UPDATE, DELETE ON auth_challenges, sessions, login_devices TO xenix;
GRANT SELECT, INSERT, UPDATE ON
    accounts, identities, wallets, credit_lots, ai_requests, subscriptions, provider_calls,
    products, orders, plan_periods, refunds, reconciliation_items
TO xenix;
GRANT SELECT, INSERT ON
    credit_ledger, credit_grant_policies, model_rates, ai_reservation_allocations,
    product_quotes, wallet_commands, operations_audit, payment_events, notice_receipts
TO xenix;
GRANT UPDATE ("resultId") ON wallet_commands TO xenix;
GRANT UPDATE ("processedAt") ON payment_events TO xenix;
GRANT USAGE ON SEQUENCE credit_ledger_id_seq TO xenix;
GRANT SELECT (provider, scope, period, currency), INSERT,
      UPDATE (amount, "observedAt", models) ON ai_cost_snapshots TO xenix;

GRANT SELECT (id, model, operation, "gatewayTariff"), UPDATE (model) ON ai_requests TO xenixbackfill;
COMMIT;
