-- iCapture System Database Schema
-- No-Contact Helmet Violation Detection System
-- Municipality of Odiongan

CREATE DATABASE IF NOT EXISTS icapture_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE icapture_db;

-- ============================================
-- Main violations table
-- ============================================
CREATE TABLE violations (
    id INT AUTO_INCREMENT PRIMARY KEY,
    violation_code VARCHAR(20) UNIQUE NOT NULL COMMENT 'Format: VL-YYYYMMDD-XXXXXXXX',
    plate_number VARCHAR(20) DEFAULT NULL COMMENT 'Officer-confirmed plate',
    plate_suggestion VARCHAR(20) DEFAULT NULL,
    plate_confirmed_at DATETIME DEFAULT NULL,
    plate_confirmed_by VARCHAR(100) DEFAULT NULL,
    violation_type ENUM('no_helmet', 'improper_helmet', 'nutshell_helmet') NOT NULL,
    
    -- The LTO simulation is optional. Detection can save a row without a plate.
    lto_owner_name VARCHAR(255) DEFAULT NULL,
    lto_lookup_status ENUM('found','not_found','not_checked') DEFAULT 'not_checked',
    lto_document_status VARCHAR(50) DEFAULT NULL,
    lto_has_unpaid_fines BOOLEAN DEFAULT FALSE,

    tracking_id VARCHAR(100) DEFAULT NULL,
    review_reason VARCHAR(32) DEFAULT NULL,
    head_blur_warning BOOLEAN DEFAULT FALSE,
    evidence_size INT DEFAULT NULL,
    evidence_status ENUM('active','archived','expired') DEFAULT 'active',
    retention_until DATETIME DEFAULT NULL,
    archive_until DATETIME DEFAULT NULL,
    archived_at DATETIME DEFAULT NULL,
    evidence_deleted_at DATETIME DEFAULT NULL,
    is_preserved BOOLEAN DEFAULT FALSE,
    is_under_review BOOLEAN DEFAULT FALSE,
    INDEX idx_evidence_status (evidence_status),
    INDEX idx_tracking_id (tracking_id),
    INDEX idx_retention_until (retention_until),
    INDEX idx_archive_until (archive_until),
    INDEX idx_is_preserved (is_preserved),
    INDEX idx_is_under_review (is_under_review),

    -- Image paths
    rider_image_path VARCHAR(255) DEFAULT NULL COMMENT 'Path to rider face image',
    plate_image_path VARCHAR(255) DEFAULT NULL COMMENT 'Path to plate image',
    
    -- Camera information
    camera_location VARCHAR(100) NOT NULL COMMENT 'Camera deployment location',
    camera_id VARCHAR(50) NOT NULL COMMENT 'Camera identifier',
    
    -- Detection metrics
    detection_confidence DECIMAL(5,4) DEFAULT NULL COMMENT 'YOLO confidence (0-1)',
    ocr_confidence DECIMAL(5,4) DEFAULT NULL COMMENT 'OCR confidence (0-1)',
    
    -- Timestamp and status
    violation_datetime DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status ENUM('pending', 'verified', 'dismissed', 'issued') DEFAULT 'pending',
    
    -- Additional information
    notes TEXT DEFAULT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    
    -- Indexes for performance
    INDEX idx_plate_number (plate_number),
    INDEX idx_violation_datetime (violation_datetime),
    INDEX idx_status (status),
    INDEX idx_camera_location (camera_location),
    INDEX idx_violation_code (violation_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================
-- Camera configuration table
-- ============================================
CREATE TABLE cameras (
    id INT AUTO_INCREMENT PRIMARY KEY,
    camera_id VARCHAR(50) UNIQUE NOT NULL,
    camera_name VARCHAR(100) DEFAULT NULL,
    camera_type ENUM('wide_angle', 'plate') NOT NULL,
    direction ENUM('eastbound', 'westbound') DEFAULT NULL,
    pair_id VARCHAR(30) DEFAULT NULL,
    pair_name VARCHAR(100) DEFAULT NULL,
    location VARCHAR(100) NOT NULL,
    ip_address VARCHAR(45) DEFAULT NULL,
    rtsp_port SMALLINT UNSIGNED DEFAULT NULL,
    rtsp_path VARCHAR(255) DEFAULT NULL,
    username VARCHAR(128) DEFAULT NULL,
    password_encrypted TEXT DEFAULT NULL,
    stream_type ENUM('main', 'sub') DEFAULT NULL,
    
    -- Stream configuration
    stream_url VARCHAR(255) NOT NULL COMMENT 'RTSP/USB path or device index',
    status ENUM('active', 'inactive', 'maintenance') DEFAULT 'active',
    active_status TINYINT(1) NOT NULL DEFAULT 1,
    
    -- Monitoring metrics
    last_frame_time DATETIME DEFAULT NULL,
    last_connection_time DATETIME DEFAULT NULL,
    total_violations INT DEFAULT 0,
    
    -- Installation info
    installed_date DATE NOT NULL,
    notes TEXT DEFAULT NULL,
    
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    
    INDEX idx_status (status),
    INDEX idx_cameras_active_status (active_status),
    INDEX idx_location (location),
    INDEX idx_cameras_pair (pair_id, camera_type),
    INDEX idx_cameras_direction (direction)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================
-- System logs table
-- ============================================
CREATE TABLE system_logs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    log_level ENUM('INFO', 'WARNING', 'ERROR', 'CRITICAL') NOT NULL,
    module VARCHAR(50) NOT NULL,
    message TEXT NOT NULL,
    details JSON DEFAULT NULL,
    
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    
    INDEX idx_log_level (log_level),
    INDEX idx_created_at (created_at),
    INDEX idx_module (module)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================
-- Admin users table (for dashboard access)
-- ============================================
CREATE TABLE admin_users (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(50) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    full_name VARCHAR(100) NOT NULL,
    role ENUM('admin', 'operator', 'viewer') DEFAULT 'operator',
    
    last_login DATETIME DEFAULT NULL,
    is_active BOOLEAN DEFAULT TRUE,
    
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    
    INDEX idx_username (username),
    INDEX idx_is_active (is_active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Dashboard credentials are configured via ADMIN_USERNAME and ADMIN_PASSWORD.
-- Register real cameras from the dashboard after setting CAMERA_CREDENTIAL_KEY.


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

-- ============================================
-- Useful queries for monitoring
-- ============================================

-- View recent violations
-- SELECT * FROM violations ORDER BY violation_datetime DESC LIMIT 20;

-- Daily violation statistics
-- SELECT DATE(violation_datetime) as date, 
--        COUNT(*) as total,
--        SUM(CASE WHEN violation_type = 'no_helmet' THEN 1 ELSE 0 END) as no_helmet,
--        SUM(CASE WHEN violation_type = 'nutshell_helmet' THEN 1 ELSE 0 END) as nutshell
-- FROM violations
-- GROUP BY DATE(violation_datetime)
-- ORDER BY date DESC;

-- Camera performance
-- SELECT camera_id, location, total_violations, last_frame_time, status
-- FROM cameras
-- ORDER BY total_violations DESC;

-- Approved citation photos
CREATE TABLE IF NOT EXISTS citation_photos (
    violation_id INT PRIMARY KEY,
    photo LONGBLOB NOT NULL,
    sha256 CHAR(64) NOT NULL,
    approved_by VARCHAR(100),
    saved_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (violation_id) REFERENCES violations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS rider_review_photos (
    violation_id INT NOT NULL,
    slot SMALLINT NOT NULL,
    captured_at DOUBLE PRECISION NOT NULL,
    blur_warning BOOLEAN NOT NULL,
    sha256 CHAR(64) NOT NULL,
    photo LONGBLOB,
    context_only BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (violation_id, slot),
    FOREIGN KEY (violation_id) REFERENCES violations(id) ON DELETE CASCADE
);

-- Footage tests
CREATE TABLE IF NOT EXISTS footage_tests (
    id VARCHAR(32) PRIMARY KEY,
    filename VARCHAR(255) NOT NULL,
    status VARCHAR(20) NOT NULL,
    active_slot SMALLINT UNIQUE,
    created_at DOUBLE PRECISION NOT NULL,
    finished_at DOUBLE PRECISION,
    progress TEXT NOT NULL,
    message VARCHAR(500) NOT NULL
);

CREATE TABLE IF NOT EXISTS footage_test_alerts (
    run_id VARCHAR(32) NOT NULL,
    image VARCHAR(48) NOT NULL,
    plate_image VARCHAR(48),
    plate_suggestion VARCHAR(20),
    ocr_confidence DOUBLE PRECISION,
    violation_type VARCHAR(32) NOT NULL,
    tracking_id VARCHAR(128) NOT NULL,
    confidence DOUBLE PRECISION NOT NULL,
    review_reason VARCHAR(32),
    photos TEXT,
    blur_warning BOOLEAN DEFAULT FALSE,
    evidence_seconds DOUBLE PRECISION NOT NULL,
    confirmed_seconds DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (run_id, image),
    FOREIGN KEY (run_id) REFERENCES footage_tests(id) ON DELETE CASCADE
);
