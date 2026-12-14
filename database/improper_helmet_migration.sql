-- Add the canonical improper-helmet violation type while retaining the legacy
-- nutshell_helmet value for existing installations and historical records.
ALTER TABLE violations
  MODIFY COLUMN violation_type
    ENUM('no_helmet', 'improper_helmet', 'nutshell_helmet') NOT NULL;

-- Normalize historical records, if any, to the new display/storage name.
UPDATE violations
SET violation_type = 'improper_helmet'
WHERE violation_type = 'nutshell_helmet';
