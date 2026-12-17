"""
Database Module for iCapture System
Handles all MySQL database operations with connection pooling and error handling

REFACTORED: Now uses SQLAlchemy connection pooling for production reliability
"""

import pymysql
from pymysql import cursors
from datetime import datetime, timedelta
import json
from hashlib import sha256
import sys
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

# Add parent directory to path for imports
sys.path.append(str(Path(__file__).parent.parent))

from config import (
    DATABASE_CONFIG, EVIDENCE_STORAGE_CONFIG, generate_violation_code,
)
from utils.logger import get_logger

# Import new connection pool module
from modules.db_pool import get_db_session, execute_query, retry_on_db_error, engine

logger = get_logger('database')

# Dismissal archives the review record independently of its evidence lifecycle.
ACTIVE_VIOLATIONS = "(status IS NULL OR status <> 'dismissed')"

class DatabaseManager:
    """
    MySQL database operations manager with SQLAlchemy connection pooling
    
    PRODUCTION READY: Uses connection pool to prevent "Internal Server Errors"
    """
    
    def __init__(self, config=None):
        """
        Initialize database manager
        
        Args:
            config: Database configuration dict (uses default if None)
        
        NOTE: Connection is now managed by pool, no manual connect() needed
        """
        self.config = config or DATABASE_CONFIG
        self.connection = None  # Legacy - kept for backward compatibility
        logger.info("DatabaseManager initialized with connection pooling")
    
    def connect(self):
        """
        Legacy method for backward compatibility
        
        NOTE: Actual connections are now pooled automatically.
        This method is maintained for code that calls it explicitly.
        """
        logger.info("Connection pooling active - manual connect() not required")
        self.connection = type('obj', (object,), {'open': True})()  # Dummy object
        return True
    
    def disconnect(self):
        """Legacy method for backward compatibility"""
        logger.info("Connection pooling active - manual disconnect() not required")
        self.connection = None
    
    @retry_on_db_error(max_retries=3, base_delay=0.5)
    def execute_query(self, query, params=None, fetch_mode='all'):
        """
        Execute SQL query with connection pooling and automatic retry
        
        Args:
            query: SQL query string (use :param for placeholders)
            params: Dictionary of parameters
            fetch_mode: 'all', 'one', or 'none'
        
        Returns:
            Query results or None
        """
        # Convert old-style %s queries to :param format if needed
        if params and isinstance(params, (list, tuple)):
            # Legacy format - convert to dict
            params_dict = {f'param_{i}': val for i, val in enumerate(params)}
            for i in range(len(params)):
                query = query.replace('%s', f':param_{i}', 1)
            params = params_dict
        
        return execute_query(query, params, fetch_mode)
    
    # ============================================
    # Violation Operations
    # ============================================
    
    @retry_on_db_error(max_retries=3, base_delay=0.5)
    def insert_violation(self, violation_data):
        """
        Insert new violation record (with connection pooling and retry)
        
        Args:
            violation_data: dict with keys:
                - violation_type: 'no_helmet' or 'nutshell_helmet'
                - plate_number: str or None
                - rider_image_path: str or None
                - plate_image_path: str or None
                - camera_location: str
                - camera_id: str
                - detection_confidence: float
                - ocr_confidence: float or None
                - notes: str or None
        
        Returns:
            int: Violation ID or None on error
        """
        try:
            from modules import storage_settings
            retention_days = int(storage_settings.get_setting('retention_days', 90))
            retention_until = datetime.now() + timedelta(days=retention_days)

            # Evidence is saved before the database insert. Reuse that code so
            # the row and both evidence filenames remain permanently linked.
            violation_code = (
                violation_data.get('violation_code') or
                generate_violation_code()
            )
            
            query = text("""
                INSERT INTO violations (
                    violation_code, plate_suggestion,
                    violation_type,
                    rider_image_path, plate_image_path,
                    camera_location, camera_id,
                    detection_confidence, ocr_confidence,
                    violation_datetime, notes,
                    evidence_size, tracking_id, review_reason, head_blur_warning, evidence_status,
                    retention_until, is_preserved, is_under_review
                ) VALUES (
                    :code, :plate,
                    :type, :rider_img, :plate_img,
                    :location, :cam_id, :det_conf, :ocr_conf, :datetime, :notes,
                    :evidence_size, :tracking_id, :review_reason, :head_blur_warning, 'active',
                    :retention_until, :is_preserved, FALSE
                )
            """)
            
            with get_db_session() as session:
                result = session.execute(query, {
                    'code': violation_code,
                    'plate': violation_data.get('plate_suggestion') or violation_data.get('plate_number'),
                    'type': violation_data['violation_type'],
                    'rider_img': violation_data.get('rider_image_path'),
                    'plate_img': violation_data.get('plate_image_path'),
                    'location': violation_data['camera_location'],
                    'cam_id': violation_data['camera_id'],
                    'det_conf': violation_data.get('detection_confidence'),
                    'ocr_conf': violation_data.get('ocr_confidence'),
                    'datetime': violation_data.get('violation_datetime') or datetime.now(),
                    'notes': violation_data.get('notes'),
                    'evidence_size': violation_data.get('evidence_size'),
                    'tracking_id': violation_data.get('tracking_id'),
                    'review_reason': violation_data.get('review_reason'),
                    'head_blur_warning': bool(violation_data.get('head_blur_warning')),
                    'retention_until': retention_until,
                    'is_preserved': bool(
                        EVIDENCE_STORAGE_CONFIG.get(
                            'preserve_all_evidence', True)),
                })
                
                violation_id = result.lastrowid
                for slot, view in enumerate(violation_data.get('rider_views', ()), 1):
                    # The lead JPEG already lives in managed evidence storage.
                    session.execute(text("""INSERT INTO rider_review_photos
                        (violation_id, slot, captured_at, blur_warning, sha256, photo, context_only)
                        VALUES (:id, :slot, :captured, :blur, :digest, :photo, :context_only)"""),
                        dict(id=violation_id, slot=slot, captured=view.timestamp, blur=view.blur_warning,
                             digest=sha256(view.jpeg).hexdigest(), photo=None if slot == 1 else view.jpeg,
                             context_only=view.context_only))
                logger.info(f"Violation inserted: {violation_code} (ID: {violation_id})")
                
                # Keep totals in the same transaction as the row and every review slot.
                session.execute(text("""UPDATE cameras SET last_frame_time=:time,
                    total_violations=COALESCE(total_violations,0)+1 WHERE camera_id=:camera"""),
                    dict(time=datetime.now(), camera=violation_data['camera_id']))
                
                return violation_id
        except IntegrityError:
            # A lost acknowledgment may cause the same prepared event to be retried.
            with engine.connect() as conn:
                existing = conn.execute(text("""SELECT id FROM violations WHERE violation_code=:code
                    AND tracking_id=:track AND camera_id=:camera AND rider_image_path=:photo"""),
                    dict(code=violation_code, track=violation_data.get('tracking_id'),
                         camera=violation_data['camera_id'], photo=violation_data.get('rider_image_path'))).scalar()
            if existing and violation_data.get('rider_views'):
                self.review_committed(violation_data)
            if not existing:
                logger.exception('Could not insert violation %s', violation_code)
            return existing
        except Exception as e:
            logger.error(f"Error inserting violation: {e}")
            return None
    
    def review_committed(self, row):
        """A lost acknowledgement must never recreate archived or expired evidence."""
        with engine.connect() as conn:
            existing = conn.execute(text("""SELECT v.camera_id, v.tracking_id, r.sha256
                FROM violations v LEFT JOIN rider_review_photos r ON v.id=r.violation_id AND r.slot=1
                WHERE v.violation_code=:code"""), dict(code=row['violation_code'])).first()
        if existing is None:
            return False
        if (existing.camera_id != row['camera_id'] or existing.tracking_id != row['tracking_id']
                or (existing.sha256 and existing.sha256 != sha256(row['rider_views'][0].jpeg).hexdigest())):
            raise RuntimeError('Conflicting review identifier. Inspect the pending job.')
        return True

    def confirm_plate(self, violation_id, number, officer, previous):
        """Only an explicit confirmation may write an official plate number."""
        # Compare the last confirmed value so a stale form cannot undo another
        # officer's correction. A changed plate requires a new photo approval.
        return execute_query(
            """UPDATE violations SET status=CASE
                       WHEN status='verified' AND plate_number<>:number THEN 'pending'
                       ELSE status END,
                   plate_number=:number, plate_confirmed_at=CURRENT_TIMESTAMP,
                   plate_confirmed_by=:officer, lto_owner_name=NULL,
                   lto_lookup_status='not_checked', lto_document_status=NULL,
                   lto_has_unpaid_fines=FALSE
               WHERE id=:id AND status NOT IN ('issued', 'dismissed')
               AND (plate_number=:previous OR (plate_number IS NULL AND :previous IS NULL))
               AND NOT EXISTS (SELECT 1 FROM citation_photos WHERE violation_id=:id)""",
            dict(id=violation_id, number=number, officer=officer, previous=previous), 'none') == 1

    def attach_plate(self, violation_id, number, confidence, path, size):
        """A delayed result must never overwrite a reviewer's changes."""
        return execute_query(
            """UPDATE violations SET plate_suggestion=:number, ocr_confidence=:confidence,
               plate_image_path=:path, evidence_size=COALESCE(evidence_size, 0)+:size
               WHERE id=:id AND status='pending' AND evidence_status='active'
               AND plate_number IS NULL AND plate_suggestion IS NULL AND plate_image_path IS NULL""",
            {'id': violation_id, 'number': number, 'confidence': confidence,
             'path': path, 'size': size}, 'none') == 1

    def references_plate(self, path):
        # A transient disconnect can make the first UPDATE succeed and its retry match zero rows.
        return bool(execute_query('SELECT id FROM violations WHERE plate_image_path=:path LIMIT 1',
                                  {'path': path}, 'one'))

    def get_violations(self, filters=None, limit=20, offset=0):
        """
        Retrieve active violations unless an explicit status is requested.
        
        Args:
            filters: dict with optional keys:
                - status: str
                - plate_number: str
                - date_from: datetime
                - date_to: datetime
                - camera_location: str
                - violation_type: str
            limit: Maximum records to return
            offset: Offset for pagination
        
        Returns:
            list: Violation records
        """
        try:
            query = """SELECT v.*, EXISTS(SELECT 1 FROM citation_photos p WHERE p.violation_id=v.id)
                       AS has_citation_photo FROM violations v WHERE """
            params = {}
            if filters and filters.get('status'):
                query += "status = :status"
                params['status'] = filters['status']
            else:
                query += ACTIVE_VIOLATIONS

            if filters:
                if 'plate_number' in filters:
                    query += " AND plate_number LIKE :plate"
                    params['plate'] = f"%{filters['plate_number']}%"
                
                if 'date_from' in filters:
                    query += " AND violation_datetime >= :date_from"
                    params['date_from'] = filters['date_from']
                
                if 'date_to' in filters:
                    query += " AND violation_datetime <= :date_to"
                    params['date_to'] = filters['date_to']
                
                if 'camera_location' in filters:
                    query += " AND camera_location = :location"
                    params['location'] = filters['camera_location']
                
                if 'violation_type' in filters:
                    query += " AND violation_type = :vtype"
                    params['vtype'] = filters['violation_type']
            
            query += " ORDER BY violation_datetime DESC, id DESC LIMIT :limit OFFSET :offset"
            params['limit'] = limit
            params['offset'] = offset
            
            results = execute_query(query, params, fetch_mode='all')
            return results if results else []
        except Exception as e:
            logger.error(f"Error fetching violations: {e}")
            raise
    
    def get_violation_by_id(self, violation_id):
        """Get single violation by ID (uses connection pooling)"""
        try:
            query = """SELECT v.*, EXISTS(SELECT 1 FROM citation_photos p WHERE p.violation_id=v.id)
                       AS has_citation_photo FROM violations v WHERE v.id = :id"""
            result = execute_query(query, {'id': violation_id}, fetch_mode='one')
            if result:
                result['rider_views'] = execute_query("""SELECT r.slot, r.captured_at, r.blur_warning, r.context_only,
                    EXISTS(SELECT 1 FROM citation_photos p WHERE p.violation_id=r.violation_id
                           AND p.sha256=r.sha256) AS approved
                    FROM rider_review_photos r WHERE r.violation_id=:id ORDER BY r.slot""", {'id': violation_id})
            return result
        except Exception as e:
            logger.error(f"Error fetching violation {violation_id}: {e}")
            return None
    
    def update_violation(self, violation_id, *, previous_status, admin_user, status=None, notes=None):
        """Save notes or a review decision and its archive history together."""
        if status not in (None, 'pending', 'dismissed'):
            raise ValueError('Verification and issuance require photo approval.')
        with engine.begin() as conn:
            result = conn.execute(text("""
                UPDATE violations
                SET status=COALESCE(:status, status), notes=COALESCE(:notes, notes)
                WHERE id=:id AND (status=:previous OR (status IS NULL AND :previous IS NULL))
            """), dict(id=violation_id, previous=previous_status, status=status, notes=notes))
            if result.rowcount != 1:
                return False

            if status and status != previous_status and 'dismissed' in (previous_status, status):
                action = 'violation_dismissed' if status == 'dismissed' else 'violation_restored'
                conn.execute(text("""
                    INSERT INTO audit_logs (admin_user, action, target_type, target_id, details)
                    VALUES (:admin, :action, 'violation', :id, :details)
                """), dict(admin=admin_user, action=action, id=violation_id,
                           details=json.dumps({'from': previous_status, 'to': status})))
            return True
    
    @retry_on_db_error(max_retries=2, base_delay=0.3)
    def check_recent_violation(self, plate_number, time_window=60):
        """
        Check if plate has recent violation (duplicate detection)
        Uses connection pooling with fast retry
        
        Args:
            plate_number: License plate to check
            time_window: Time window in seconds
        
        Returns:
            bool: True if recent violation exists
        """
        try:
            query = """
                SELECT COUNT(*) as count FROM violations
                WHERE plate_number = :plate
                AND violation_datetime >= DATE_SUB(NOW(), INTERVAL :window SECOND)
            """
            result = execute_query(query, {'plate': plate_number, 'window': time_window}, fetch_mode='one')
            return result and result['count'] > 0
        except Exception as e:
            logger.error(f"Error checking recent violation: {e}")
            return False
    
    # ============================================
    # Statistics & Reports
    # ============================================
    
    def get_statistics(self, date_from=None, date_to=None):
        """Count live violations within the inclusive local date bounds."""
        predicates, bounds = [ACTIVE_VIOLATIONS], {}
        if date_from is not None:
            predicates.append('violation_datetime >= :date_from')
            bounds['date_from'] = date_from
        if date_to is not None:
            predicates.append('violation_datetime <= :date_to')
            bounds['date_to'] = date_to
        source = ' FROM violations WHERE ' + ' AND '.join(predicates)

        total = execute_query('SELECT COUNT(*) AS total' + source, bounds, fetch_mode='one')
        stats = {'total_violations': total['total']}
        for column, key in [('violation_type', 'by_type'), ('status', 'by_status')]:
            rows = execute_query(f'SELECT {column}, COUNT(*) AS count{source} GROUP BY {column}',
                                 bounds, fetch_mode='all')
            stats[key] = {row[column]: row['count'] for row in rows}
        stats['by_location'] = execute_query(
            'SELECT camera_location, COUNT(*) AS count' + source +
            ' GROUP BY camera_location ORDER BY count DESC, camera_location', bounds, fetch_mode='all')
        return stats
    
    # ============================================
    # Camera Operations
    # ============================================
    
    @retry_on_db_error(max_retries=2, base_delay=0.3)
    def update_camera_stats(self, camera_id):
        """Update camera's last frame time and violation count (with connection pooling)"""
        try:
            query = text("""
                UPDATE cameras 
                SET last_frame_time = :time, 
                    total_violations = total_violations + 1
                WHERE camera_id = :cam_id
            """)
            with get_db_session() as session:
                session.execute(query, {'time': datetime.now(), 'cam_id': camera_id})
        except Exception as e:
            logger.error(f"Error updating camera stats: {e}")
    
    def get_camera_status(self):
        """Get status of all cameras (uses connection pooling)"""
        try:
            query = "SELECT * FROM cameras ORDER BY camera_id"
            results = execute_query(query, {}, fetch_mode='all')
            return results if results else []
        except Exception as e:
            logger.error(f"Error fetching camera status: {e}")
            return []
    
    # ============================================
    # System Logs
    # ============================================
    
    def insert_log(self, level, module, message, details=None):
        """Insert system log entry (uses connection pooling)"""
        try:
            query = """
                INSERT INTO system_logs (log_level, module, message, details)
                VALUES (:level, :module, :message, :details)
            """
            execute_query(query, {
                'level': level,
                'module': module,
                'message': message,
                'details': json.dumps(details) if details else None
            }, fetch_mode='none')
        except Exception as e:
            logger.error(f"Error inserting log: {e}")

    # ============================================
    # Storage Management Operations
    # ============================================

    def set_preservation(self, violation_id: int, is_preserved: bool, admin_user: str = None) -> tuple:
        """
        Sets or removes evidence preservation using deterministic row locking (FOR UPDATE).
        If evidence is already expired, preservation is rejected with 409 Conflict.
        Returns: (success: bool, status_code: int, message: str)
        """
        conn = engine.raw_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, evidence_status, is_preserved
                FROM violations
                WHERE id = %s
                FOR UPDATE
            """, (violation_id,))
            row = cursor.fetchone()
            if not row:
                cursor.close()
                conn.close()
                return False, 404, "Violation not found"

            v_id, status, current_preserved = row
            if is_preserved and status == 'expired':
                cursor.close()
                conn.close()
                return False, 409, "Evidence has already expired and been removed. Preservation is no longer applicable."

            cursor.execute("""
                UPDATE violations
                SET is_preserved = %s
                WHERE id = %s
            """, (is_preserved, violation_id))

            action = 'evidence_preserved' if is_preserved else 'preservation_removed'
            cursor.execute("""
                INSERT INTO audit_logs (admin_user, action, target_type, target_id, details, created_at)
                VALUES (%s, %s, 'violation', %s, %s, NOW())
            """, (admin_user, action, violation_id, json.dumps({
                'violation_id': violation_id,
                'is_preserved': is_preserved,
                'admin_user': admin_user
            })))

            conn.commit()
            cursor.close()
            conn.close()
            msg = "Evidence preserved successfully" if is_preserved else "Preservation removed"
            return True, 200, msg
        except Exception as e:
            logger.error(f"Error updating preservation for violation {violation_id}: {e}")
            try:
                conn.rollback()
                conn.close()
            except:
                pass
            return False, 500, str(e)

    def set_under_review(self, violation_id: int, is_under_review: bool, admin_user: str = None) -> tuple:
        """
        Sets or removes under-review status using deterministic row locking (FOR UPDATE).
        Returns: (success: bool, status_code: int, message: str)
        """
        conn = engine.raw_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, evidence_status, is_under_review
                FROM violations
                WHERE id = %s
                FOR UPDATE
            """, (violation_id,))
            row = cursor.fetchone()
            if not row:
                cursor.close()
                conn.close()
                return False, 404, "Violation not found"

            cursor.execute("""
                UPDATE violations
                SET is_under_review = %s
                WHERE id = %s
            """, (is_under_review, violation_id))

            action = 'review_started' if is_under_review else 'review_ended'
            cursor.execute("""
                INSERT INTO audit_logs (admin_user, action, target_type, target_id, details, created_at)
                VALUES (%s, %s, 'violation', %s, %s, NOW())
            """, (admin_user, action, violation_id, json.dumps({
                'violation_id': violation_id,
                'is_under_review': is_under_review,
                'admin_user': admin_user
            })))

            conn.commit()
            cursor.close()
            conn.close()
            msg = "Violation marked under review" if is_under_review else "Review flag cleared"
            return True, 200, msg
        except Exception as e:
            logger.error(f"Error updating review status for violation {violation_id}: {e}")
            try:
                conn.rollback()
                conn.close()
            except:
                pass
            return False, 500, str(e)

    def get_audit_logs(self, limit: int = 50, offset: int = 0, action: str = None, target_type: str = None) -> list:
        """Retrieves paginated audit log entries with optional filters."""
        try:
            query = "SELECT * FROM audit_logs WHERE 1=1"
            params = {}
            if action:
                query += " AND action = :action"
                params['action'] = action
            if target_type:
                query += " AND target_type = :target_type"
                params['target_type'] = target_type

            query += " ORDER BY created_at DESC LIMIT :limit OFFSET :offset"
            params['limit'] = limit
            params['offset'] = offset

            return execute_query(query, params, fetch_mode='all')
        except Exception as e:
            logger.error(f"Error fetching audit logs: {e}")
            return []

    def log_audit(self, action: str, target_type: str = None, target_id: int = None, details: dict = None, admin_user: str = None):
        """Creates an audit log entry."""
        try:
            query = """
                INSERT INTO audit_logs (admin_user, action, target_type, target_id, details, created_at)
                VALUES (:admin_user, :action, :target_type, :target_id, :details, NOW())
            """
            execute_query(query, {
                'admin_user': admin_user,
                'action': action,
                'target_type': target_type,
                'target_id': target_id,
                'details': json.dumps(details) if details else None
            }, fetch_mode='none')
        except Exception as e:
            logger.error(f"Error writing audit log: {e}")

# Singleton instance
_db_manager = None

def get_database():
    """Get or create database manager singleton"""
    global _db_manager
    if _db_manager is None:
        _db_manager = DatabaseManager()
        _db_manager.connect()
    return _db_manager

if __name__ == '__main__':
    # Test database operations
    print("Testing Database Module...")
    db = DatabaseManager()
    
    if db.connect():
        print("✓ Connection successful")
        
        # Test violation insert
        test_violation = {
            'violation_type': 'no_helmet',
            'plate_number': 'ABC-1234',
            'camera_location': 'Test Location',
            'camera_id': 'CAM-TEST-001',
            'detection_confidence': 0.95
        }
        
        violation_id = db.insert_violation(test_violation)
        if violation_id:
            print(f"✓ Test violation inserted (ID: {violation_id})")
        
        # Test retrieval
        violations = db.get_violations(limit=5)
        print(f"✓ Retrieved {len(violations)} violations")
        
        # Test statistics
        stats = db.get_statistics()
        print(f"✓ Statistics: {stats.get('total_violations', 0)} total violations")
        
        db.disconnect()
    else:
        print("✗ Connection failed")
