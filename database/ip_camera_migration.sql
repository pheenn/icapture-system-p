-- Additive migration for managed Hikvision/RTSP cameras. Run once against icapture_db.
ALTER TABLE cameras
  ADD COLUMN camera_name VARCHAR(100) NULL AFTER camera_id,
  ADD COLUMN direction ENUM('eastbound','westbound') NULL AFTER camera_type,
  ADD COLUMN pair_id VARCHAR(30) NULL AFTER direction,
  ADD COLUMN pair_name VARCHAR(100) NULL AFTER pair_id,
  ADD COLUMN ip_address VARCHAR(45) NULL AFTER location,
  ADD COLUMN rtsp_port SMALLINT UNSIGNED NULL AFTER ip_address,
  ADD COLUMN rtsp_path VARCHAR(255) NULL AFTER rtsp_port,
  ADD COLUMN username VARCHAR(128) NULL AFTER rtsp_path,
  ADD COLUMN password_encrypted TEXT NULL AFTER username,
  ADD COLUMN stream_type ENUM('main','sub') NULL AFTER password_encrypted,
  ADD COLUMN active_status TINYINT(1) NOT NULL DEFAULT 1 AFTER status,
  ADD COLUMN last_connection_time DATETIME NULL AFTER last_frame_time,
  ADD INDEX idx_cameras_active_status (active_status),
  ADD INDEX idx_cameras_pair (pair_id, camera_type),
  ADD INDEX idx_cameras_direction (direction);
