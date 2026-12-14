-- Simulated rider notification support for the academic prototype.
-- No external SMS or email provider is contacted by this migration or feature.

USE icapture_db;

ALTER TABLE lto_vehicles
    ADD COLUMN IF NOT EXISTS owner_email VARCHAR(255) DEFAULT NULL AFTER owner_contact,
    ADD COLUMN IF NOT EXISTS contact_verified BOOLEAN DEFAULT FALSE AFTER owner_email;

-- Populate fictional test addresses for the existing fictional LTO owners.
UPDATE lto_vehicles
SET owner_email = CONCAT(
        LOWER(REPLACE(REPLACE(owner_name, ' ', '.'), '''', '')),
        '@example.test'
    ),
    contact_verified = TRUE
WHERE owner_email IS NULL;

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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE OR REPLACE VIEW lto_owner_lookup AS
SELECT
    v.plate_number,
    v.owner_name,
    v.owner_address,
    v.owner_contact,
    v.owner_email,
    v.contact_verified,
    v.vehicle_make,
    v.vehicle_model,
    v.vehicle_color,
    v.registration_status,
    v.registration_expiry,
    v.is_fully_registered,
    v.has_or_cr,
    v.has_drivers_license,
    v.has_insurance,
    v.has_emission_test,
    v.total_violations,
    v.total_unpaid_fines,
    v.last_violation_date,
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
FROM lto_vehicles v;
