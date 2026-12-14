"""
Storage Maintenance Worker for iCapture System
Handles scheduled and manual maintenance cycles with MySQL advisory locking (GET_LOCK/RELEASE_LOCK),
lifecycle transitions (active -> archived -> expired), emergency cleanup, storage forecasting,
and reconciliation.
"""

import os
import time
import json
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, Optional, Tuple, List

import sys
sys.path.append(str(Path(__file__).resolve().parent.parent))

from config import DATA_DIR, EVIDENCE_STORAGE_CONFIG
from modules import storage_settings
from modules import evidence_manager
from modules.db_pool import engine
from utils.logger import get_logger

logger = get_logger('maintenance')

_maintenance_thread: Optional[threading.Thread] = None
_stop_event = threading.Event()
_cached_stats: Optional[Dict[str, Any]] = None
_cached_stats_time: float = 0


def is_archive_on_different_volume() -> bool:
    """Detects whether archive directory is on a different filesystem volume than active evidence."""
    active_path = evidence_manager.ACTIVE_ROOT
    archive_path = evidence_manager.get_archive_dir()

    try:
        if os.name == 'nt':
            # Windows drive letters (e.g. C: vs D:)
            drive_active = os.path.splitdrive(str(active_path))[0].upper()
            drive_archive = os.path.splitdrive(str(archive_path))[0].upper()
            return drive_active != drive_archive and drive_archive != ''
        else:
            # POSIX st_dev
            return os.stat(str(active_path)).st_dev != os.stat(str(archive_path)).st_dev
    except Exception as e:
        logger.warning(f"Error checking storage volumes: {e}")
        return False


def run_maintenance_with_lock(scheduled: bool = True, mode: str = 'all') -> Dict[str, Any]:
    """
    Executes maintenance routines protected by a MySQL advisory lock on a pinned connection.
    Guarantees that multiple workers/processes cannot run maintenance simultaneously.

    Args:
        scheduled: True if invoked by background timer, False if triggered by admin manual API.
        mode: 'all', 'archive_only', 'cleanup_only', 'reconcile_only'

    Returns:
        dict summary of actions taken
    """
    raw_conn = engine.raw_connection()
    try:
        cursor = raw_conn.cursor()
        timeout = 0 if scheduled else 5
        cursor.execute("SELECT GET_LOCK(%s, %s)", ('icapture_maintenance', timeout))
        lock_res = cursor.fetchone()
        acquired = lock_res[0] if lock_res else 0

        if acquired != 1:
            logger.info("Maintenance advisory lock is held by another worker. Skipping execution.")
            if not scheduled:
                return {
                    'success': False,
                    'error': 'Maintenance is currently running by another worker. Please try again shortly.'
                }
            return {'success': False, 'message': 'Lock held by another process', 'skipped': True}

        try:
            result = _execute_maintenance_pipeline(raw_conn, mode=mode, scheduled=scheduled)
            return result
        finally:
            try:
                cursor.execute("SELECT RELEASE_LOCK(%s)", ('icapture_maintenance',))
                raw_conn.commit()
            except Exception as e:
                logger.warning(f"Error releasing MySQL maintenance lock: {e}")
    except Exception as e:
        logger.error(f"Maintenance execution error: {e}")
        try:
            raw_conn.rollback()
        except:
            pass
        return {'success': False, 'error': str(e)}
    finally:
        try:
            cursor.close()
            raw_conn.close()
        except:
            pass


def _execute_maintenance_pipeline(conn, mode: str = 'all', scheduled: bool = True) -> Dict[str, Any]:
    """Internal maintenance runner executed while advisory lock is held."""
    summary = {
        'success': True,
        'mode': mode,
        'scheduled': scheduled,
        'archived_count': 0,
        'archived_bytes': 0,
        'deleted_count': 0,
        'deleted_bytes': 0,
        'emergency_triggered': False,
        'reconciled_issues': [],
        'timestamp': datetime.now().isoformat()
    }

    auto_archive = storage_settings.get_setting('auto_archive_enabled', True)
    auto_cleanup = storage_settings.get_setting('auto_cleanup_enabled', True)

    cursor = conn.cursor()

    # 1. Emergency check
    storage_stat = evidence_manager.get_physical_storage_status()
    emergency_th = storage_settings.get_setting('emergency_threshold', 95)
    disk_usage = storage_stat['disk']['usage_percent']

    if disk_usage >= emergency_th:
        summary['emergency_triggered'] = True
        logger.warning(f"EMERGENCY: Disk usage is {disk_usage}%, exceeding {emergency_th}%. Running emergency cleanup.")
        # Step 1 of emergency: purge eligible expired evidence
        del_count, del_bytes = _run_cleanup_cycle(conn, limit=100)
        summary['deleted_count'] += del_count
        summary['deleted_bytes'] += del_bytes

        # Re-check
        storage_stat_after = evidence_manager.get_physical_storage_status()
        if storage_stat_after['disk']['usage_percent'] >= emergency_th and is_archive_on_different_volume():
            # Step 2: Archive eligible active records to offload to external volume
            arch_count, arch_bytes = _run_archive_cycle(conn, limit=100)
            summary['archived_count'] += arch_count
            summary['archived_bytes'] += arch_bytes

        storage_stat_final = evidence_manager.get_physical_storage_status()
        if storage_stat_final['disk']['usage_percent'] >= emergency_th:
            cursor.execute("""
                INSERT INTO audit_logs (admin_user, action, target_type, details, created_at)
                VALUES (NULL, 'emergency_alert', 'storage', %s, NOW())
            """, (json.dumps({
                'disk_usage_pct': storage_stat_final['disk']['usage_percent'],
                'message': 'No eligible evidence for automatic cleanup. Administrator intervention or storage expansion required.'
            }),))
            conn.commit()

    # 2. Regular cycles
    if mode in ('all', 'archive_only'):
        if not scheduled or auto_archive:
            arch_count, arch_bytes = _run_archive_cycle(conn)
            summary['archived_count'] += arch_count
            summary['archived_bytes'] += arch_bytes

    if mode in ('all', 'cleanup_only'):
        if not scheduled or auto_cleanup:
            del_count, del_bytes = _run_cleanup_cycle(conn)
            summary['deleted_count'] += del_count
            summary['deleted_bytes'] += del_bytes

    if mode in ('all', 'reconcile_only'):
        summary['reconciled_issues'] = evidence_manager.reconcile_storage()

    # Log completion audit
    action_name = 'scheduled_maintenance' if scheduled else f"manual_{mode}"
    cursor.execute("""
        INSERT INTO audit_logs (admin_user, action, target_type, details, created_at)
        VALUES (NULL, %s, 'storage', %s, NOW())
    """, (action_name, json.dumps({
        'archived': summary['archived_count'],
        'archived_bytes': summary['archived_bytes'],
        'deleted': summary['deleted_count'],
        'deleted_bytes': summary['deleted_bytes'],
        'reconciled_count': len(summary['reconciled_issues'])
    })))
    conn.commit()
    cursor.close()

    logger.info(f"Maintenance finished: archived {summary['archived_count']}, deleted {summary['deleted_count']}")
    return summary


def _run_archive_cycle(conn, limit: int = 50) -> Tuple[int, int]:
    """Finds active managed violations whose retention_until has passed and archives them."""
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id
        FROM violations
        WHERE evidence_status = 'active'
          AND retention_until IS NOT NULL
          AND retention_until <= NOW()
          AND is_preserved = FALSE
          AND is_under_review = FALSE
        ORDER BY retention_until ASC
        LIMIT %s
    """, (limit,))
    candidate_ids = [r[0] for r in cursor.fetchall()]
    cursor.close()

    total_archived = 0
    total_bytes = 0

    for vid in candidate_ids:
        try:
            ok, msg, freed = evidence_manager.archive_violation_evidence(vid, conn)
            if ok:
                total_archived += 1
                total_bytes += freed
        except Exception as e:
            logger.error(f"Error archiving violation {vid}: {e}")
            try:
                cur = conn.cursor()
                cur.execute("""
                    INSERT INTO audit_logs (admin_user, action, target_type, target_id, details, created_at)
                    VALUES (NULL, 'archive_failure', 'storage', %s, %s, NOW())
                """, (vid, json.dumps({'error_message': str(e), 'violation_id': vid})))
                conn.commit()
                cur.close()
            except:
                pass

    return total_archived, total_bytes


def _run_cleanup_cycle(conn, limit: int = 50) -> Tuple[int, int]:
    """Finds archived violations whose archive_until has passed and expires them safely."""
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id
        FROM violations
        WHERE evidence_status = 'archived'
          AND archive_until IS NOT NULL
          AND archive_until <= NOW()
          AND is_preserved = FALSE
          AND is_under_review = FALSE
        ORDER BY archive_until ASC
        LIMIT %s
    """, (limit,))
    candidate_ids = [r[0] for r in cursor.fetchall()]
    cursor.close()

    total_deleted = 0
    total_bytes = 0

    for vid in candidate_ids:
        try:
            ok, msg, freed = evidence_manager.expire_violation_evidence(vid, conn)
            if ok:
                total_deleted += 1
                total_bytes += freed
        except Exception as e:
            logger.error(f"Error expiring evidence for violation {vid}: {e}")
            try:
                cur = conn.cursor()
                cur.execute("""
                    INSERT INTO audit_logs (admin_user, action, target_type, target_id, details, created_at)
                    VALUES (NULL, 'cleanup_failure', 'storage', %s, %s, NOW())
                """, (vid, json.dumps({'error_message': str(e), 'violation_id': vid})))
                conn.commit()
                cur.close()
            except:
                pass

    return total_deleted, total_bytes


def calculate_storage_forecast(observation_period_days: int = 30) -> Dict[str, Any]:
    """
    Calculates storage forecast counting ZERO-VIOLATION calendar days (User Correction #3).
    total managed evidence generated during observation period / number of CALENDAR DAYS in period.
    """
    conn = engine.raw_connection()
    cursor = conn.cursor()

    # Query earliest managed violation date to determine actual observation calendar days
    cursor.execute("""
        SELECT MIN(violation_datetime), MAX(violation_datetime),
               SUM(COALESCE(evidence_size, 0)), COUNT(id)
        FROM violations
        WHERE retention_until IS NOT NULL
          AND violation_datetime >= DATE_SUB(NOW(), INTERVAL %s DAY)
    """, (observation_period_days,))
    row = cursor.fetchone()
    cursor.close()
    conn.close()

    min_dt, max_dt, total_managed_bytes, count_records = row
    total_managed_bytes = int(total_managed_bytes or 0)
    count_records = int(count_records or 0)

    # Require minimum data threshold (at least 3 records)
    if not min_dt or count_records < 3:
        return {
            'has_forecast': False,
            'reason': 'Not enough historical data to generate forecast (minimum 3 managed violations required).',
            'average_evidence_per_calendar_day': 0,
            'estimated_days_remaining': None,
            'observation_calendar_days': 0,
            'disclaimer': 'Forecast is an estimate based on evidence generation rates and does not account for external file usage or manual cleanups.'
        }

    # Calendar days calculation
    now = datetime.now()
    delta_days = (now.date() - min_dt.date()).days + 1
    # Bounded by observation period
    calendar_days = max(1, min(observation_period_days, delta_days))

    # Average evidence generated per CALENDAR DAY
    avg_bytes_per_calendar_day = total_managed_bytes / calendar_days

    # Free disk space
    storage_stat = evidence_manager.get_physical_storage_status()
    free_bytes = storage_stat['disk']['free']

    estimated_days = None
    if avg_bytes_per_calendar_day > 0:
        estimated_days = int(free_bytes // avg_bytes_per_calendar_day)

    return {
        'has_forecast': True,
        'average_evidence_per_calendar_day': int(avg_bytes_per_calendar_day),
        'estimated_days_remaining': estimated_days,
        'observation_calendar_days': calendar_days,
        'total_managed_bytes_in_period': total_managed_bytes,
        'managed_violations_in_period': count_records,
        'disclaimer': 'Estimate can change due to evidence cleanup, archive transfers, disk expansion, or varying violation volume.'
    }


def get_historical_storage_metrics() -> Dict[str, Any]:
    """
    Returns database-derived historical storage metrics:
    SUM(evidence_size), averages, and monthly generation breakdown.
    """
    conn = engine.raw_connection()
    cursor = conn.cursor()

    # All-time historical generated
    cursor.execute("""
        SELECT SUM(COALESCE(evidence_size, 0)),
               AVG(evidence_size),
               COUNT(id)
        FROM violations
        WHERE evidence_size IS NOT NULL
    """)
    all_time = cursor.fetchone()
    total_gen = int(all_time[0] or 0)
    avg_per_viol = int(all_time[1] or 0)
    count_managed = int(all_time[2] or 0)

    # This month generated
    cursor.execute("""
        SELECT SUM(COALESCE(evidence_size, 0))
        FROM violations
        WHERE evidence_size IS NOT NULL
          AND violation_datetime >= DATE_FORMAT(NOW(), '%Y-%m-01 00:00:00')
    """)
    month_row = cursor.fetchone()
    this_month_gen = int(month_row[0] or 0) if month_row else 0

    # Monthly breakdown (last 6 months)
    cursor.execute("""
        SELECT DATE_FORMAT(violation_datetime, '%Y-%m') as month_str,
               COUNT(id) as total_violations,
               SUM(COALESCE(evidence_size, 0)) as total_bytes,
               SUM(CASE WHEN evidence_status = 'archived' THEN 1 ELSE 0 END) as archived_count,
               SUM(CASE WHEN evidence_status = 'expired' THEN 1 ELSE 0 END) as expired_count
        FROM violations
        WHERE violation_datetime >= DATE_SUB(NOW(), INTERVAL 6 MONTH)
        GROUP BY month_str
        ORDER BY month_str ASC
    """)
    monthly_rows = cursor.fetchall()
    cursor.close()
    conn.close()

    monthly_data = []
    for r in monthly_rows:
        monthly_data.append({
            'month': r[0],
            'violations_count': int(r[1]),
            'generated_bytes': int(r[2] or 0),
            'archived_count': int(r[3] or 0),
            'expired_count': int(r[4] or 0)
        })

    return {
        'total_generated': total_gen,
        'avg_per_violation': avg_per_viol,
        'managed_violations_count': count_managed,
        'this_month_generated': this_month_gen,
        'monthly_breakdown': monthly_data
    }


def maintenance_worker_loop():
    """Background thread runner executed periodically."""
    logger.info("Storage maintenance background worker started")
    interval = int(EVIDENCE_STORAGE_CONFIG.get('maintenance_interval_seconds', 3600))

    while not _stop_event.is_set():
        try:
            logger.info("Starting scheduled maintenance cycle...")
            run_maintenance_with_lock(scheduled=True, mode='all')
        except Exception as e:
            logger.error(f"Error in maintenance background loop: {e}")

        # Sleep in short increments to allow fast shutdown
        for _ in range(interval):
            if _stop_event.is_set():
                break
            time.sleep(1)

    logger.info("Storage maintenance background worker stopped")


def start_maintenance_worker():
    """Starts the background maintenance worker thread if not already running."""
    global _maintenance_thread, _stop_event
    if _maintenance_thread and _maintenance_thread.is_alive():
        return False

    _stop_event.clear()
    _maintenance_thread = threading.Thread(
        target=maintenance_worker_loop,
        daemon=True,
        name="StorageMaintenance"
    )
    _maintenance_thread.start()
    return True


def stop_maintenance_worker():
    """Signals background maintenance worker to terminate."""
    global _maintenance_thread, _stop_event
    if not _maintenance_thread or not _maintenance_thread.is_alive():
        return False

    _stop_event.set()
    _maintenance_thread.join(timeout=3)
    return True
