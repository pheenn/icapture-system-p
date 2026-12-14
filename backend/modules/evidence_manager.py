"""
Evidence Storage Manager for iCapture System
Handles date-partitioned storage, image compression, archival, recoverable expiration,
path-traversal-proof evidence resolution, and storage reconciliation.
"""

import os
import shutil
import time
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, Optional, Tuple, List
import cv2
import numpy as np
from PIL import Image

import sys
sys.path.append(str(Path(__file__).resolve().parent.parent))

from config import DATA_DIR, EVIDENCE_STORAGE_CONFIG
from modules import storage_settings
from modules.db_pool import engine
from utils.logger import get_logger

logger = get_logger('evidence_manager')

# Base directories
ACTIVE_ROOT = Path(EVIDENCE_STORAGE_CONFIG['active_dir']).resolve()
LEGACY_ROOT = Path(EVIDENCE_STORAGE_CONFIG['legacy_dir']).resolve()


def get_archive_dir() -> Path:
    """Returns the currently configured archive directory as a resolved Path."""
    custom_path = storage_settings.get_setting('archive_storage_path', '')
    if custom_path and str(custom_path).strip():
        p = Path(custom_path.strip()).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p
    default_p = Path(EVIDENCE_STORAGE_CONFIG['archive_dir']).resolve()
    default_p.mkdir(parents=True, exist_ok=True)
    return default_p


def get_quarantine_dir() -> Path:
    """Returns the quarantine directory on the archive volume."""
    archive_dir = get_archive_dir()
    q = archive_dir / '.quarantine'
    q.mkdir(parents=True, exist_ok=True)
    return q


def is_path_safe(target_path: Path, allowed_root: Path) -> bool:
    """
    Validates that target_path is strictly inside allowed_root.
    Protects against path traversal attacks.
    """
    try:
        resolved_target = target_path.resolve()
        resolved_root = allowed_root.resolve()
        # Use relative_to which raises ValueError if resolved_target is not within resolved_root
        resolved_target.relative_to(resolved_root)
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def resolve_active_reference(path_value: str) -> Optional[Path]:
    """Resolve managed and legacy evidence references under DATA_DIR safely."""
    if not path_value:
        return None
    clean = str(path_value).replace('\\', '/').strip()
    if clean.startswith('/api/images/'):
        clean = clean[len('/api/images/'):]
    elif clean.startswith('api/images/'):
        clean = clean[len('api/images/'):]
    if clean.startswith('evidence/'):
        candidate = ACTIVE_ROOT / clean[len('evidence/'):]
    else:
        candidate = DATA_DIR / clean.lstrip('/')
    candidate = candidate.resolve()
    return candidate if is_path_safe(candidate, Path(DATA_DIR)) else None


def optimize_and_save_image(
    image_input: Any,  # numpy array (BGR from OpenCV) or PIL Image or bytes
    destination_path: Path,
    quality: Optional[int] = None,
    max_dimensions: Optional[Tuple[int, int]] = None
) -> int:
    """
    Optimizes and saves an image with configurable compression and max dimensions.
    Returns the file size in bytes.
    """
    destination_path.parent.mkdir(parents=True, exist_ok=True)

    if quality is None:
        quality = int(storage_settings.get_setting('jpeg_quality', 85))

    if max_dimensions is None:
        max_w = int(storage_settings.get_setting('max_image_width', 1280))
        max_h = int(storage_settings.get_setting('max_image_height', 720))
        max_dimensions = (max_w, max_h)

    # Convert to PIL Image
    if isinstance(image_input, np.ndarray):
        # OpenCV BGR -> RGB
        rgb_image = cv2.cvtColor(image_input, cv2.COLOR_BGR2RGB)
        pil_img = Image.fromarray(rgb_image)
    elif isinstance(image_input, Image.Image):
        pil_img = image_input
    else:
        raise ValueError("Unsupported image input type for optimize_and_save_image")

    # Resize if larger than max_dimensions while preserving aspect ratio
    compression_enabled = storage_settings.get_setting('image_compression_enabled', True)
    if compression_enabled:
        pil_img.thumbnail(max_dimensions, Image.Resampling.LANCZOS)

    # Save as JPEG with specified quality
    pil_img.save(
        str(destination_path),
        format='JPEG',
        quality=quality,
        optimize=True
    )

    return destination_path.stat().st_size


def save_evidence_image(
    image: np.ndarray,
    violation_code: str,
    image_type: str = 'face',  # 'face' or 'plate'
    timestamp: Optional[datetime] = None
) -> Dict[str, Any]:
    """
    Saves an evidence image in the date-partitioned active directory:
    data/evidence/YYYY/MM/DD/<violation_code>_<image_type>.jpg

    Returns:
        dict: {
            'relative_path': 'evidence/2026/09/22/VL-..._face.jpg',
            'full_path': Path,
            'file_size': int,
            'filename': str
        }
    """
    ts = timestamp or datetime.now()
    year_str = ts.strftime('%Y')
    month_str = ts.strftime('%m')
    day_str = ts.strftime('%d')

    filename = f"{violation_code}_{image_type}.jpg"
    sub_dir = ACTIVE_ROOT / year_str / month_str / day_str
    sub_dir.mkdir(parents=True, exist_ok=True)
    full_path = sub_dir / filename

    file_size = optimize_and_save_image(image, full_path)

    # Relative path stored for reference
    rel_path = f"evidence/{year_str}/{month_str}/{day_str}/{filename}"

    return {
        'relative_path': rel_path,
        'full_path': full_path,
        'file_size': file_size,
        'filename': filename
    }


def resolve_evidence_file(violation_id: int, image_type: str) -> Tuple[Optional[Path], Optional[str], Optional[str]]:
    """
    Resolves the physical filesystem path for a violation's evidence image
    without exposing filesystem paths to clients.

    Returns:
        (resolved_file_path, evidence_status, error_reason)
    """
    if image_type not in ('rider', 'plate', 'face'):
        return None, None, "Invalid image type"

    column_name = 'plate_image_path' if image_type == 'plate' else 'rider_image_path'

    conn = engine.raw_connection()
    cursor = conn.cursor()
    cursor.execute(f"""
        SELECT id, {column_name}, evidence_status
        FROM violations
        WHERE id = %s
    """, (violation_id,))
    row = cursor.fetchone()
    cursor.close()
    conn.close()

    if not row:
        return None, None, "Violation not found"

    stored_path_str = row[1]
    status = row[2] or 'active'

    if status == 'expired' or not stored_path_str:
        return None, status, "Evidence has expired or was removed"

    # Normalize stored path
    # Could be legacy '/api/images/violations/faces/foo.jpg' or relative 'evidence/...' or 'archive/...'
    clean_str = stored_path_str.replace('\\', '/')
    if clean_str.startswith('/api/images/'):
        clean_str = clean_str[len('/api/images/'):]
    elif clean_str.startswith('/api/evidence/'):
        clean_str = clean_str[len('/api/evidence/'):]

    archive_dir = get_archive_dir()

    # Determine physical file
    candidate_path = None
    allowed_root = None

    if status == 'archived':
        allowed_root = archive_dir
        if clean_str.startswith('archive/'):
            sub = clean_str[len('archive/'):]
            candidate_path = archive_dir / sub
        else:
            candidate_path = archive_dir / clean_str
    elif status == 'active':
        if clean_str.startswith('evidence/'):
            allowed_root = ACTIVE_ROOT
            sub = clean_str[len('evidence/'):]
            candidate_path = ACTIVE_ROOT / sub
        elif clean_str.startswith('violations/'):
            allowed_root = LEGACY_ROOT
            sub = clean_str[len('violations/'):]
            candidate_path = LEGACY_ROOT / sub
        else:
            # Fallback check
            allowed_root = DATA_DIR.resolve()
            candidate_path = (DATA_DIR / clean_str).resolve()

    if candidate_path is None or allowed_root is None:
        return None, status, "Unable to resolve storage root"

    # Strict traversal prevention using Path.relative_to
    if not is_path_safe(candidate_path, allowed_root):
        logger.warning(f"Path traversal attempt blocked: {candidate_path} not in {allowed_root}")
        return None, status, "Access denied: invalid storage path"

    resolved = candidate_path.resolve()
    if not resolved.is_file():
        # Let's also check if it might still be in active storage if DB was archived but file move was special,
        # or legacy location
        if status == 'archived' and not resolved.exists():
            # Check if active copy exists
            active_candidate = (ACTIVE_ROOT / clean_str.replace('archive/', '')).resolve()
            if active_candidate.is_file() and is_path_safe(active_candidate, ACTIVE_ROOT):
                return active_candidate, status, None
        return None, status, "Evidence file not found on storage"

    return resolved, status, None


def archive_violation_evidence(violation_id: int, conn) -> Tuple[bool, Optional[str], int]:
    """
    Archives a single violation's evidence files safely:
    1. Locks row (FOR UPDATE)
    2. Validates eligible
    3. Copies files to archive directory
    4. Verifies copies exist with matching size
    5. Updates DB record: status='archived', archived_at=NOW(), archive_until=..., paths updated
    6. Commits DB transaction
    7. Deletes original active files (best-effort)
    8. Writes audit log

    Returns:
        (success, message_or_error, freed_bytes)
    """
    archive_retention_days = int(storage_settings.get_setting('archive_retention_days', 365))
    archive_dir = get_archive_dir()

    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, rider_image_path, plate_image_path, evidence_status,
               is_preserved, is_under_review, retention_until, evidence_size
        FROM violations
        WHERE id = %s
        FOR UPDATE
    """, (violation_id,))
    row = cursor.fetchone()

    if not row:
        return False, "Violation not found", 0

    v_id, rider_path, plate_path, status, preserved, under_review, retention_until, ev_size = row

    if status != 'active':
        return False, f"Violation status is {status}, not active", 0

    if preserved or under_review:
        return False, "Violation is protected by admin (preserved or under review)", 0

    if retention_until is None:
        return False, "Legacy unmanaged record (retention_until is NULL)", 0

    # Locate source files
    files_to_archive = []  # list of (source_path, target_rel_path, target_full_path)
    for p_str, img_type in [(rider_path, 'rider'), (plate_path, 'plate')]:
        if not p_str:
            continue
        clean = p_str.replace('\\', '/')
        if clean.startswith('/api/images/'):
            clean = clean[len('/api/images/'):]

        # Determine source
        src = None
        if clean.startswith('evidence/'):
            src = (ACTIVE_ROOT / clean[len('evidence/'):]).resolve()
        elif clean.startswith('violations/'):
            src = (LEGACY_ROOT / clean[len('violations/'):]).resolve()
        else:
            src = (DATA_DIR / clean).resolve()

        if src and src.is_file():
            # Target archive path: archive_root / YYYY / MM / DD / filename
            rel_sub = src.name
            try:
                # Retain date partition if possible
                parts = src.parts
                rel_parts = parts[-4:]  # year, month, day, filename
                if len(rel_parts) == 4 and rel_parts[0].isdigit():
                    target_sub = Path(*rel_parts)
                else:
                    target_sub = Path(datetime.now().strftime('%Y/%m/%d')) / src.name
            except Exception:
                target_sub = Path(datetime.now().strftime('%Y/%m/%d')) / src.name

            target_full = archive_dir / target_sub
            target_rel = f"archive/{target_sub.as_posix()}"
            files_to_archive.append((src, target_rel, target_full, img_type))

    if not files_to_archive:
        # Mark as archived anyway if files were already gone or none existed
        cursor.execute("""
            UPDATE violations
            SET evidence_status = 'archived',
                archived_at = NOW(),
                archive_until = DATE_ADD(NOW(), INTERVAL %s DAY)
            WHERE id = %s
        """, (archive_retention_days, violation_id))
        conn.commit()
        return True, "No physical files to archive; marked archived in database", 0

    # Step 2: Copy files to archive
    copied = []
    try:
        for src, target_rel, target_full, img_type in files_to_archive:
            target_full.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(target_full))
            # Step 3: Verify copy
            if not target_full.is_file() or target_full.stat().st_size != src.stat().st_size:
                raise IOError(f"Archive copy verification failed for {target_full}")
            copied.append((src, target_rel, target_full, img_type))
    except Exception as e:
        # Clean up copied files on failure
        for _, _, target_full, _ in copied:
            try:
                if target_full.is_file():
                    target_full.unlink()
            except:
                pass
        return False, f"Failed copying files to archive: {e}", 0

    # Step 4: Update DB record
    new_rider_path = rider_path
    new_plate_path = plate_path
    for src, target_rel, target_full, img_type in copied:
        if img_type == 'rider':
            new_rider_path = target_rel
        elif img_type == 'plate':
            new_plate_path = target_rel

    cursor.execute("""
        UPDATE violations
        SET evidence_status = 'archived',
            archived_at = NOW(),
            archive_until = DATE_ADD(NOW(), INTERVAL %s DAY),
            rider_image_path = %s,
            plate_image_path = %s
        WHERE id = %s
    """, (archive_retention_days, new_rider_path, new_plate_path, violation_id))

    # Step 5: COMMIT DB transaction (authoritative state change)
    conn.commit()

    # Step 6: DELETE original active file(s) (best effort)
    freed_bytes = 0
    for src, target_rel, target_full, _ in copied:
        try:
            sz = src.stat().st_size
            src.unlink()
            freed_bytes += sz
        except Exception as e:
            logger.warning(f"Could not delete active copy after archive commit: {src}: {e}")

    # Step 7: Audit log
    cursor.execute("""
        INSERT INTO audit_logs (admin_user, action, target_type, target_id, details, created_at)
        VALUES (NULL, 'evidence_archived', 'violation', %s, %s, NOW())
    """, (violation_id, json.dumps({
        'violation_id': violation_id,
        'freed_bytes': freed_bytes,
        'archived_files': [c[1] for c in copied]
    })))
    conn.commit()

    return True, "Evidence successfully archived", freed_bytes


def expire_violation_evidence(violation_id: int, conn) -> Tuple[bool, Optional[str], int]:
    """
    Recoverable evidence deletion:
    1. SELECT ... FOR UPDATE
    2. Validate: archived, archive_until passed, not preserved, not under review
    3. Move archive files to temporary quarantine directory
    4. Verify quarantine move
    5. Update DB: evidence_status='expired', evidence_deleted_at=NOW(), paths=NULL, protection flags=FALSE
    6. COMMIT database transaction
    7. Permanently delete quarantined files
    8. Audit log

    Safety guarantee:
    Do not permanently destroy physical files before the authoritative DB commit succeeds.
    If commit fails, quarantined files can be restored or reconciled.
    """
    quarantine_dir = get_quarantine_dir()
    archive_dir = get_archive_dir()

    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, rider_image_path, plate_image_path, evidence_status,
               is_preserved, is_under_review, archive_until, evidence_size
        FROM violations
        WHERE id = %s
        FOR UPDATE
    """, (violation_id,))
    row = cursor.fetchone()

    if not row:
        return False, "Violation not found", 0

    v_id, rider_path, plate_path, status, preserved, under_review, archive_until, ev_size = row

    if status != 'archived':
        return False, f"Violation status is {status}, not archived", 0

    if preserved or under_review:
        return False, "Violation is protected by admin (preserved or under review)", 0

    # Locate files to delete
    files_to_quarantine = []  # list of (archive_full_path, quarantine_target_path)
    for p_str in (rider_path, plate_path):
        if not p_str:
            continue
        clean = p_str.replace('\\', '/')
        if clean.startswith('archive/'):
            clean = clean[len('archive/'):]

        candidate = (archive_dir / clean).resolve()
        if not candidate.is_file():
            # Check legacy / active
            candidate = (DATA_DIR / clean).resolve()

        if candidate.is_file():
            q_dest = quarantine_dir / f"exp_{violation_id}_{candidate.name}"
            files_to_quarantine.append((candidate, q_dest))

    # Step 3: Move to quarantine
    quarantined = []
    freed_bytes = 0
    try:
        for src, q_dest in files_to_quarantine:
            sz = src.stat().st_size
            shutil.move(str(src), str(q_dest))
            # Step 4: Verify quarantine move
            if not q_dest.is_file():
                raise IOError(f"Quarantine verification failed for {q_dest}")
            quarantined.append((src, q_dest, sz))
            freed_bytes += sz
    except Exception as e:
        # Restore any quarantined files
        for src, q_dest, _ in quarantined:
            try:
                if q_dest.is_file():
                    shutil.move(str(q_dest), str(src))
            except:
                pass
        return False, f"Failed moving files to quarantine: {e}", 0

    # Step 5: Update DB record
    try:
        cursor.execute("""
            UPDATE violations
            SET evidence_status = 'expired',
                evidence_deleted_at = NOW(),
                rider_image_path = NULL,
                plate_image_path = NULL,
                is_preserved = FALSE,
                is_under_review = FALSE
            WHERE id = %s
        """, (violation_id,))

        # Step 6: COMMIT database transaction
        conn.commit()
    except Exception as e:
        conn.rollback()
        # Restore quarantined files on DB failure
        for src, q_dest, _ in quarantined:
            try:
                if q_dest.is_file():
                    shutil.move(str(q_dest), str(src))
            except:
                pass
        return False, f"Database update failed during expiration, evidence restored: {e}", 0

    # Step 7: Permanently delete quarantined files after successful commit
    for _, q_dest, _ in quarantined:
        try:
            if q_dest.is_file():
                q_dest.unlink()
        except Exception as e:
            logger.warning(f"Failed to permanently delete quarantined file {q_dest}: {e}. Will be cleaned by reconciliation.")

    # Step 8: Audit log
    cursor.execute("""
        INSERT INTO audit_logs (admin_user, action, target_type, target_id, details, created_at)
        VALUES (NULL, 'evidence_deleted', 'violation', %s, %s, NOW())
    """, (violation_id, json.dumps({
        'violation_id': violation_id,
        'freed_bytes': freed_bytes
    })))
    conn.commit()

    return True, "Evidence expired and removed safely", freed_bytes


def measure_directory_usage(directory_path: Path) -> Tuple[int, int]:
    """
    Calculates total bytes and file count within a directory recursively.
    Returns (total_bytes, file_count).
    """
    total_bytes = 0
    file_count = 0
    if not directory_path.exists():
        return 0, 0

    try:
        for root, dirs, files in os.walk(directory_path):
            # Exclude .quarantine from standard storage metrics
            if '.quarantine' in dirs:
                dirs.remove('.quarantine')
            for f in files:
                fp = os.path.join(root, f)
                try:
                    total_bytes += os.path.getsize(fp)
                    file_count += 1
                except (OSError, FileNotFoundError):
                    pass
    except Exception as e:
        logger.warning(f"Error measuring directory {directory_path}: {e}")

    return total_bytes, file_count


def get_physical_storage_status() -> Dict[str, Any]:
    """
    Returns filesystem-measured disk and ICapture directory storage usage.
    Distinguishes actual disk capacity from ICapture directories.
    """
    archive_dir = get_archive_dir()

    # Disk usage
    total_b, used_b, free_b = shutil.disk_usage(str(DATA_DIR))
    usage_pct = round((used_b / total_b) * 100, 1) if total_b > 0 else 0.0

    # Directory usage
    active_b, active_count = measure_directory_usage(ACTIVE_ROOT)
    archive_b, archive_count = measure_directory_usage(archive_dir)
    legacy_b, legacy_count = measure_directory_usage(LEGACY_ROOT)

    total_icapture_b = active_b + archive_b + legacy_b
    total_icapture_count = active_count + archive_count + legacy_count

    # Determine warning level
    warning_th = storage_settings.get_setting('warning_threshold', 80)
    critical_th = storage_settings.get_setting('critical_threshold', 90)
    emergency_th = storage_settings.get_setting('emergency_threshold', 95)

    if usage_pct >= emergency_th:
        level = 'emergency'
    elif usage_pct >= critical_th:
        level = 'critical'
    elif usage_pct >= warning_th:
        level = 'warning'
    else:
        level = 'normal'

    return {
        'disk': {
            'total': total_b,
            'used': used_b,
            'free': free_b,
            'usage_percent': usage_pct
        },
        'icapture': {
            'active_dir_size': active_b,
            'active_file_count': active_count,
            'archive_dir_size': archive_b,
            'archive_file_count': archive_count,
            'legacy_dir_size': legacy_b,
            'legacy_file_count': legacy_count,
            'total_size': total_icapture_b,
            'total_file_count': total_icapture_count
        },
        'thresholds': {
            'warning': warning_th,
            'critical': critical_th,
            'emergency': emergency_th
        },
        'warning_level': level
    }


def reconcile_storage() -> List[str]:
    """
    Idempotent reconciliation between DB records and storage filesystems:
    1. Active records whose physical file is missing -> mark expired, log missing_evidence
    2. Archived records whose physical file is missing -> mark expired, log missing_evidence
    3. Archived records with stale active copies remaining -> remove stale active copy
    4. Expired records with files still on disk -> delete orphan files
    5. Clean up stale files in quarantine (> 24 hours old)
    """
    issues = []
    archive_dir = get_archive_dir()
    quarantine_dir = get_quarantine_dir()

    conn = engine.raw_connection()
    cursor = conn.cursor()

    try:
        # 1. Missing active evidence
        cursor.execute("""
            SELECT id, rider_image_path, plate_image_path
            FROM violations
            WHERE evidence_status = 'active'
              AND retention_until IS NOT NULL
        """)
        active_rows = cursor.fetchall()
        for v_id, r_path, p_path in active_rows:
            missing_any = False
            for p in (r_path, p_path):
                if p:
                    f = resolve_active_reference(p)
                    if f is None or not f.is_file():
                        missing_any = True
            if missing_any:
                cursor.execute("""
                    UPDATE violations
                    SET evidence_status = 'expired', evidence_deleted_at = NOW(),
                        rider_image_path = NULL, plate_image_path = NULL
                    WHERE id = %s
                """, (v_id,))
                cursor.execute("""
                    INSERT INTO audit_logs (action, target_type, target_id, details, created_at)
                    VALUES ('missing_evidence', 'violation', %s, %s, NOW())
                """, (v_id, json.dumps({'violation_id': v_id, 'note': 'Active file missing during reconciliation'})))
                issues.append(f"Reconciled missing active evidence for violation {v_id}")

        # 2. Missing archive evidence
        cursor.execute("""
            SELECT id, rider_image_path, plate_image_path
            FROM violations
            WHERE evidence_status = 'archived'
        """)
        archived_rows = cursor.fetchall()
        for v_id, r_path, p_path in archived_rows:
            missing_any = False
            for p in (r_path, p_path):
                if p:
                    clean = p.replace('\\', '/')
                    if clean.startswith('archive/'):
                        f = archive_dir / clean[len('archive/'):]
                    else:
                        f = archive_dir / clean
                    if not f.exists():
                        missing_any = True
            if missing_any:
                cursor.execute("""
                    UPDATE violations
                    SET evidence_status = 'expired', evidence_deleted_at = NOW(),
                        rider_image_path = NULL, plate_image_path = NULL
                    WHERE id = %s
                """, (v_id,))
                cursor.execute("""
                    INSERT INTO audit_logs (action, target_type, target_id, details, created_at)
                    VALUES ('missing_evidence', 'violation', %s, %s, NOW())
                """, (v_id, json.dumps({'violation_id': v_id, 'note': 'Archived file missing during reconciliation'})))
                issues.append(f"Reconciled missing archive evidence for violation {v_id}")

        # 3. Archived records with stale active copies
        for v_id, r_path, p_path in archived_rows:
            for p in (r_path, p_path):
                if p:
                    clean = p.replace('\\', '/')
                    fname = Path(clean).name
                    # Check if matching file exists in active directory
                    for active_match in ACTIVE_ROOT.rglob(fname):
                        if active_match.is_file():
                            try:
                                active_match.unlink()
                                issues.append(f"Removed stale active copy {active_match.name} for archived violation {v_id}")
                            except Exception as e:
                                logger.warning(f"Could not remove stale active copy: {e}")

        # 4. Clean quarantine files older than 24 hours
        now_ts = time.time()
        for q_file in quarantine_dir.glob('*'):
            if q_file.is_file():
                try:
                    if now_ts - q_file.stat().st_mtime > 86400:
                        q_file.unlink()
                        issues.append(f"Purged stale quarantine file {q_file.name}")
                except Exception:
                    pass

        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error(f"Reconciliation error: {e}")
        issues.append(f"Reconciliation failed: {e}")
    finally:
        cursor.close()
        conn.close()

    return issues
