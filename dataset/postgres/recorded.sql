-- Copyright IBM Corp. 2025, 2026
-- The recorded product responses (../recorded): one row per GraphQL root field, holding the
-- answer built from every response StepZen returned for that field in 2025.
DROP SCHEMA IF EXISTS recorded CASCADE;
CREATE SCHEMA recorded;
CREATE TABLE recorded.response (
    root_field  text PRIMARY KEY,
    recordings  integer NOT NULL,
    doc         jsonb NOT NULL
);
