"""
Applies the storage migration to MySQL database safely.
"""
import argparse
import sys
from pathlib import Path

# Add backend directory to path
backend_dir = Path(__file__).resolve().parent
sys.path.append(str(backend_dir))

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

from modules.db_pool import engine

def run_migration(include_simulation=False):
    print("Connecting to database...")
    conn = engine.raw_connection()
    cursor = conn.cursor()

    camera_columns = [
        ('camera_name', 'VARCHAR(100) DEFAULT NULL'),
        ('ip_address', 'VARCHAR(45) DEFAULT NULL'),
        ('rtsp_port', 'SMALLINT UNSIGNED DEFAULT NULL'),
        ('rtsp_path', 'VARCHAR(255) DEFAULT NULL'),
        ('username', 'VARCHAR(128) DEFAULT NULL'),
        ('password_encrypted', 'TEXT'),
        ('stream_type', "ENUM('main','sub') DEFAULT NULL"),
        ('active_status', 'TINYINT(1) NOT NULL DEFAULT 1'),
        ('last_connection_time', 'DATETIME DEFAULT NULL'),
        ('direction', "ENUM('eastbound','westbound') DEFAULT NULL"),
        ('pair_id', 'VARCHAR(30) DEFAULT NULL'),
        ('pair_name', 'VARCHAR(100) DEFAULT NULL'),
    ]
    for col_name, col_type in camera_columns:
        cursor.execute(
            "SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cameras' AND COLUMN_NAME = %s",
            (col_name,)
        )
        if not cursor.fetchone():
            cursor.execute(f"ALTER TABLE cameras ADD COLUMN {col_name} {col_type}")
            print(f"Added camera column: {col_name}")

    if include_simulation:
        migrate_simulation(cursor)

    camera_indexes = [
        ('idx_cameras_active_status', 'active_status'),
        ('idx_cameras_pair', 'pair_id, camera_type'),
        ('idx_cameras_direction', 'direction'),
    ]
    for idx_name, columns in camera_indexes:
        cursor.execute(
            "SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'cameras' AND INDEX_NAME = %s",
            (idx_name,)
        )
        if not cursor.fetchone():
            cursor.execute(f"ALTER TABLE cameras ADD INDEX {idx_name} ({columns})")
            print(f"Added camera index: {idx_name}")

    columns_to_add = [
        ('plate_suggestion', 'VARCHAR(20) DEFAULT NULL'),
        ('plate_confirmed_at', 'DATETIME DEFAULT NULL'),
        ('plate_confirmed_by', 'VARCHAR(100) DEFAULT NULL'),
        ('review_reason', 'VARCHAR(32) DEFAULT NULL'),
        ('head_blur_warning', 'BOOLEAN DEFAULT FALSE'),
        ('lto_owner_name', 'VARCHAR(255) DEFAULT NULL'),
        ('lto_lookup_status', "ENUM('found','not_found','not_checked') DEFAULT 'not_checked'"),
        ('lto_document_status', 'VARCHAR(50) DEFAULT NULL'),
        ('lto_has_unpaid_fines', 'BOOLEAN DEFAULT FALSE'),
        ('evidence_size', 'INT DEFAULT NULL COMMENT "Total bytes of all evidence files (rider + plate combined)"'),
        ('tracking_id', 'VARCHAR(100) DEFAULT NULL COMMENT "Camera-scoped tracking key (camera_id:track_id:session)"'),
        ('is_preserved', 'BOOLEAN DEFAULT FALSE COMMENT "Admin-protected: blocks all automatic operations"'),
        ('is_under_review', 'BOOLEAN DEFAULT FALSE COMMENT "Under admin review: blocks all automatic operations"'),
        ('evidence_status', "ENUM('active','archived','expired') DEFAULT 'active' COMMENT 'Storage lifecycle state'"),
        ('retention_until', 'DATETIME DEFAULT NULL COMMENT "When eligible for archival (NULL = legacy/unmanaged)"'),
        ('archive_until', 'DATETIME DEFAULT NULL COMMENT "When archived evidence eligible for image deletion"'),
        ('archived_at', 'DATETIME DEFAULT NULL COMMENT "When evidence was moved to archive storage"'),
        ('evidence_deleted_at', 'DATETIME DEFAULT NULL COMMENT "When evidence image files were removed"'),
    ]

    for col_name, col_type in columns_to_add:
        cursor.execute(
            "SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND COLUMN_NAME = %s",
            (col_name,)
        )
        if not cursor.fetchone():
            cursor.execute(f"ALTER TABLE violations ADD COLUMN {col_name} {col_type}")
            print(f"✓ Added column: {col_name}")
        else:
            print(f"- Column exists: {col_name}")

    # A pending number predating this release might be an OCR guess. Preserve
    # it for review. A second upgrade must not undo an officer's decision.
    cursor.execute("""UPDATE violations SET plate_suggestion=plate_number, plate_number=NULL,
                      lto_owner_name=NULL, lto_lookup_status='not_checked',
                      lto_document_status=NULL, lto_has_unpaid_fines=FALSE
                      WHERE status='pending' AND plate_number IS NOT NULL
                      AND plate_confirmed_at IS NULL""")

    indexes_to_add = [
        ('idx_evidence_status', 'evidence_status'),
        ('idx_retention_until', 'retention_until'),
        ('idx_archive_until', 'archive_until'),
        ('idx_is_preserved', 'is_preserved'),
        ('idx_is_under_review', 'is_under_review'),
        ('idx_tracking_id', 'tracking_id'),
    ]

    for idx_name, col_name in indexes_to_add:
        cursor.execute(
            "SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'violations' AND INDEX_NAME = %s",
            (idx_name,)
        )
        if not cursor.fetchone():
            cursor.execute(f"ALTER TABLE violations ADD INDEX {idx_name} ({col_name})")
            print(f"✓ Added index: {idx_name}")
        else:
            print(f"- Index exists: {idx_name}")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS storage_settings (
            setting_key   VARCHAR(50)  PRIMARY KEY,
            setting_value VARCHAR(255) NOT NULL,
            description   TEXT         DEFAULT NULL,
            updated_by    VARCHAR(50)  DEFAULT NULL,
            updated_at    TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """)
    print("✓ Verified table: storage_settings")

    default_settings = [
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
        ('emergency_threshold', '95', 'Disk usage emergency threshold percentage'),
    ]

    for key, val, desc in default_settings:
        cursor.execute(
            "INSERT IGNORE INTO storage_settings (setting_key, setting_value, description) VALUES (%s, %s, %s)",
            (key, val, desc)
        )
    print("✓ Seeded default settings in storage_settings")

    cursor.execute("""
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
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """)
    print("✓ Verified table: audit_logs")

    # Use the same idempotent table definitions as a fresh installation.
    schema = (backend_dir.parent / 'database/schema.sql').read_text(encoding='utf-8')
    for statement in schema.split('-- Approved citation photos\n', 1)[1].split(';'):
        if statement.strip():
            cursor.execute(statement)
    cursor.execute("SHOW COLUMNS FROM rider_review_photos LIKE 'context_only'")
    if not cursor.fetchone():
        cursor.execute("ALTER TABLE rider_review_photos ADD COLUMN context_only BOOLEAN NOT NULL DEFAULT FALSE")
    for column, definition in [('review_reason', 'VARCHAR(32)'), ('blur_warning', 'BOOLEAN DEFAULT FALSE'),
                               ('photos', 'TEXT'), ('plate_image', 'VARCHAR(48)'),
                               ('plate_suggestion', 'VARCHAR(20)'), ('ocr_confidence', 'DOUBLE PRECISION')]:
        cursor.execute("SHOW COLUMNS FROM footage_test_alerts LIKE %s", (column,))
        if not cursor.fetchone():
            cursor.execute(f"ALTER TABLE footage_test_alerts ADD COLUMN {column} {definition}")
    conn.commit()
    cursor.close()
    conn.close()
    from modules.citation_photos import preserve_existing_citations
    preserve_existing_citations()
    print("🎉 Storage migration successfully applied!")

def migrate_simulation(cursor):
    lto_contact_columns = [
        ('owner_email', 'VARCHAR(255) DEFAULT NULL'),
        ('contact_verified', 'BOOLEAN DEFAULT FALSE'),
    ]
    for col_name, col_type in lto_contact_columns:
        cursor.execute(
            "SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'lto_vehicles' AND COLUMN_NAME = %s",
            (col_name,)
        )
        if not cursor.fetchone():
            cursor.execute(f"ALTER TABLE lto_vehicles ADD COLUMN {col_name} {col_type}")
            print(f"Added LTO test-contact column: {col_name}")

    cursor.execute("""
        UPDATE lto_vehicles
        SET owner_email = CONCAT(
                LOWER(REPLACE(owner_name, ' ', '.')),
                '@example.test'
            ),
            contact_verified = TRUE
        WHERE owner_email IS NULL
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS violation_notifications (
            id INT AUTO_INCREMENT PRIMARY KEY,
            notification_reference VARCHAR(40) NOT NULL UNIQUE,
            violation_id INT NOT NULL,
            plate_number VARCHAR(20) NOT NULL,
            owner_name VARCHAR(255) NOT NULL,
            channel ENUM('sms', 'email') NOT NULL,
            recipient VARCHAR(255) NOT NULL,
            message_body TEXT NOT NULL,
            delivery_status ENUM('pending', 'sent', 'delivered', 'failed') NOT NULL DEFAULT 'pending',
            provider_name VARCHAR(50) NOT NULL DEFAULT 'SIMULATED',
            provider_response VARCHAR(255) DEFAULT NULL,
            approved_by VARCHAR(50) NOT NULL,
            approved_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            sent_at DATETIME DEFAULT NULL,
            delivered_at DATETIME DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_notification_violation (violation_id),
            INDEX idx_notification_status (delivery_status),
            INDEX idx_notification_created (created_at),
            CONSTRAINT fk_notification_violation
                FOREIGN KEY (violation_id) REFERENCES violations(id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """)
    print("Verified simulated rider-notification data structures")

    cursor.execute("""
        CREATE OR REPLACE VIEW lto_owner_lookup AS
        SELECT v.plate_number, v.owner_name, v.owner_address, v.owner_contact,
               v.owner_email, v.contact_verified, v.vehicle_make, v.vehicle_model,
               v.vehicle_color, v.registration_status, v.registration_expiry,
               v.is_fully_registered, v.has_or_cr, v.has_drivers_license,
               v.has_insurance, v.has_emission_test, v.total_violations,
               v.total_unpaid_fines, v.last_violation_date,
               CASE
                   WHEN v.registration_status = 'unregistered' THEN 'Unregistered'
                   WHEN v.registration_status = 'suspended' THEN 'Suspended'
                   WHEN v.registration_status = 'active' AND v.registration_expiry > CURDATE() AND v.is_fully_registered = TRUE THEN 'Fully Registered'
                   WHEN v.registration_status = 'active' AND v.registration_expiry > CURDATE() AND v.is_fully_registered = FALSE THEN 'Missing Documents'
                   WHEN v.registration_status = 'active' AND v.registration_expiry <= CURDATE() THEN 'Expired'
                   WHEN v.registration_status = 'expired' THEN 'Expired'
                   ELSE 'Invalid'
               END AS validity_status,
               CASE
                   WHEN v.has_or_cr = FALSE THEN 'No OR/CR'
                   WHEN v.has_drivers_license = FALSE THEN 'No License'
                   WHEN v.has_or_cr = TRUE AND v.has_drivers_license = TRUE THEN 'Complete'
                   ELSE 'Unknown'
               END AS document_status
        FROM lto_vehicles v
    """)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--include-simulation', action='store_true',
                        help='Also update existing demo LTO tables and populate simulated contacts')
    run_migration(parser.parse_args().include_simulation)
