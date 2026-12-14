-- ==========================================================
-- iCapture Storage Management Migration
-- Adds evidence lifecycle tracking, storage settings, and audit logs
-- ==========================================================

USE icapture_db;

-- 1. Add storage management columns to violations table if they do not exist
-- Using a stored procedure for safe/idempotent column additions in MySQL

DROP PROCEDURE IF EXISTS upgrade_violations_for_storage;
DELIMITER //
CREATE PROCEDURE upgrade_violations_for_storage()
BEGIN
    -- evidence_size
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = 'evidence_size'
    ) THEN
        ALTER TABLE violations ADD COLUMN evidence_size INT DEFAULT NULL 
            COMMENT 'Total bytes of all evidence files (rider + plate combined)';
    END IF;

    -- tracking_id
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = 'tracking_id'
    ) THEN
        ALTER TABLE violations ADD COLUMN tracking_id VARCHAR(100) DEFAULT NULL 
            COMMENT 'Camera-scoped tracking key (camera_id:track_id:session)';
    END IF;

    -- is_preserved
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = 'is_preserved'
    ) THEN
        ALTER TABLE violations ADD COLUMN is_preserved BOOLEAN DEFAULT FALSE 
            COMMENT 'Admin-protected: blocks all automatic operations';
    END IF;

    -- is_under_review
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = 'is_under_review'
    ) THEN
        ALTER TABLE violations ADD COLUMN is_under_review BOOLEAN DEFAULT FALSE 
            COMMENT 'Under admin review: blocks all automatic operations';
    END IF;

    -- evidence_status
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = 'evidence_status'
    ) THEN
        ALTER TABLE violations ADD COLUMN evidence_status ENUM('active','archived','expired') DEFAULT 'active' 
            COMMENT 'Storage lifecycle state';
    END IF;

    -- retention_until
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = 'retention_until'
    ) THEN
        ALTER TABLE violations ADD COLUMN retention_until DATETIME DEFAULT NULL 
            COMMENT 'When eligible for archival (NULL = legacy/unmanaged)';
    END IF;

    -- archive_until
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = 'archive_until'
    ) THEN
        ALTER TABLE violations ADD COLUMN archive_until DATETIME DEFAULT NULL 
            COMMENT 'When archived evidence eligible for image deletion';
    END IF;

    -- archived_at
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = 'archived_at'
    ) THEN
        ALTER TABLE violations ADD COLUMN archived_at DATETIME DEFAULT NULL 
            COMMENT 'When evidence was moved to archive storage';
    END IF;

    -- evidence_deleted_at
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = 'evidence_deleted_at'
    ) THEN
        ALTER TABLE violations ADD COLUMN evidence_deleted_at DATETIME DEFAULT NULL 
            COMMENT 'When evidence image files were removed';
    END IF;

    -- Indexes
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND INDEX_NAME = 'idx_evidence_status'
    ) THEN
        ALTER TABLE violations ADD INDEX idx_evidence_status (evidence_status);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND INDEX_NAME = 'idx_retention_until'
    ) THEN
        ALTER TABLE violations ADD INDEX idx_retention_until (retention_until);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND INDEX_NAME = 'idx_archive_until'
    ) THEN
        ALTER TABLE violations ADD INDEX idx_archive_until (archive_until);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND INDEX_NAME = 'idx_is_preserved'
    ) THEN
        ALTER TABLE violations ADD INDEX idx_is_preserved (is_preserved);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND INDEX_NAME = 'idx_is_under_review'
    ) THEN
        ALTER TABLE violations ADD INDEX idx_is_under_review (is_under_review);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS 
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND INDEX_NAME = 'idx_tracking_id'
    ) THEN
        ALTER TABLE violations ADD INDEX idx_tracking_id (tracking_id);
    END IF;

END //
DELIMITER ;

CALL upgrade_violations_for_storage();
DROP PROCEDURE IF EXISTS upgrade_violations_for_storage;

-- 2. Create storage_settings table
CREATE TABLE IF NOT EXISTS storage_settings (
    setting_key   VARCHAR(50)  PRIMARY KEY,
    setting_value VARCHAR(255) NOT NULL,
    description   TEXT         DEFAULT NULL,
    updated_by    VARCHAR(50)  DEFAULT NULL,
    updated_at    TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Seed default storage settings if not present
INSERT IGNORE INTO storage_settings (setting_key, setting_value, description) VALUES
('retention_days', '90', 'Active retention period in days before archiving'),
('archive_retention_days', '365', 'Archive retention period in days before evidence deletion'),
('archive_storage_path', '', 'Custom storage directory for archives (empty = default data/archive)'),
('duplicate_cooldown_seconds', '30', 'Cooldown window to deduplicate same rider/plate'),
('auto_archive_enabled', 'true', 'Enable automatic scheduled archival of active evidence'),
('auto_cleanup_enabled', 'true', 'Enable automatic scheduled deletion of expired evidence'),
('image_compression_enabled', 'true', 'Enable automatic image optimization/compression on capture'),
('max_image_width', '1280', 'Maximum stored evidence image width in pixels'),
('max_image_height', '720', 'Maximum stored evidence image height in pixels'),
('jpeg_quality', '85', 'Stored evidence image JPEG quality (50-100)'),
('warning_threshold', '80', 'Disk usage warning threshold percentage'),
('critical_threshold', '90', 'Disk usage critical threshold percentage'),
('emergency_threshold', '95', 'Disk usage emergency threshold percentage');

-- 3. Create audit_logs table
CREATE TABLE IF NOT EXISTS audit_logs (
    id           INT AUTO_INCREMENT PRIMARY KEY,
    admin_user   VARCHAR(50)  DEFAULT NULL COMMENT 'NULL = system/automated worker',
    action       VARCHAR(50)  NOT NULL,
    target_type  VARCHAR(30)  DEFAULT NULL COMMENT 'violation, settings, storage',
    target_id    INT          DEFAULT NULL COMMENT 'violation_id if applicable',
    details      JSON         DEFAULT NULL,
    created_at   TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,

    INDEX idx_action (action),
    INDEX idx_created_at (created_at),
    INDEX idx_target (target_type, target_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
