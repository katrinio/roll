-- Consent to product analytics. NULL: not asked yet, 0: refused, 1: allowed.
ALTER TABLE users ADD COLUMN analytics_consent INTEGER CHECK (analytics_consent IN (0, 1));
ALTER TABLE users ADD COLUMN analytics_consent_at TEXT;
-- A random id used only in analytics, made at the first consent: never the id above.
ALTER TABLE users ADD COLUMN analytics_id TEXT;
