-- Dynamic camera-pair support. Apply only when these columns/indexes do not
-- already exist (apply_migration.py performs that check for existing installs).
ALTER TABLE cameras
  ADD COLUMN direction ENUM('eastbound','westbound') NULL AFTER camera_type,
  ADD COLUMN pair_id VARCHAR(30) NULL AFTER direction,
  ADD COLUMN pair_name VARCHAR(100) NULL AFTER pair_id,
  ADD INDEX idx_cameras_pair (pair_id, camera_type),
  ADD INDEX idx_cameras_direction (direction);

-- Existing managed cameras remain usable but must be assigned a direction and
-- pair from Camera Management before they participate in a dedicated pair.
