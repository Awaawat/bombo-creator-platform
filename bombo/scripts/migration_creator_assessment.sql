-- Demo evidence is mandatory: normal assessments persist as JSON null; positioning experiments persist signed evidence.
BEGIN;
ALTER TABLE creator_experiments ADD COLUMN IF NOT EXISTS conflict_assessment JSONB;
UPDATE creator_experiments SET conflict_assessment='null'::jsonb WHERE conflict_assessment IS NULL;
ALTER TABLE creator_experiments ALTER COLUMN conflict_assessment SET NOT NULL;
ALTER TABLE creator_experiment_confirmations ADD COLUMN IF NOT EXISTS assessment_hash CHAR(64);
COMMIT;
