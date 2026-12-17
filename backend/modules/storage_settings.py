"""
Storage Settings Module for iCapture System
Provides persistent, database-backed configuration for evidence storage lifecycle,
retention policies, disk thresholds, and compression with validation and audit logging.
"""

import os
import json
import time
from pathlib import Path
from typing import Dict, Any, Tuple, Optional

import sys
sys.path.append(str(Path(__file__).resolve().parent.parent))

from config import EVIDENCE_STORAGE_CONFIG, DATA_DIR
from modules.db_pool import engine
from utils.logger import get_logger

logger = get_logger('storage_settings')

# Type definitions and default fallbacks
DEFAULT_SETTINGS = {
    'retention_days': (90, int),
    'archive_retention_days': (365, int),
    'archive_storage_path': ('', str),
    'duplicate_cooldown_seconds': (30, int),
    'auto_archive_enabled': (True, bool),
    'auto_cleanup_enabled': (True, bool),
    'image_compression_enabled': (True, bool),
    'max_image_width': (1280, int),
    'max_image_height': (720, int),
    'jpeg_quality': (85, int),
    'warning_threshold': (80, int),
    'critical_threshold': (90, int),
    'emergency_threshold': (95, int),
}

# Validation constraints
VALIDATION_RULES = {
    'retention_days': lambda v: 7 <= int(v) <= 365,
    'archive_retention_days': lambda v: 30 <= int(v) <= 1825,
    'duplicate_cooldown_seconds': lambda v: 5 <= int(v) <= 300,
    'max_image_width': lambda v: 640 <= int(v) <= 3840,
    'max_image_height': lambda v: 480 <= int(v) <= 2160,
    'jpeg_quality': lambda v: 50 <= int(v) <= 100,
    'warning_threshold': lambda v: 50 <= int(v) <= 94,
    'critical_threshold': lambda v: 60 <= int(v) <= 97,
    'emergency_threshold': lambda v: 70 <= int(v) <= 99,
}

ERROR_MESSAGES = {
    'retention_days': 'Retention days must be between 7 and 365 days.',
    'archive_retention_days': 'Archive retention days must be between 30 and 1825 days.',
    'duplicate_cooldown_seconds': 'Cooldown seconds must be between 5 and 300 seconds.',
    'max_image_width': 'Max image width must be between 640 and 3840 pixels.',
    'max_image_height': 'Max image height must be between 480 and 2160 pixels.',
    'jpeg_quality': 'JPEG quality must be between 50 and 100.',
    'warning_threshold': 'Warning threshold must be between 50% and 94%.',
    'critical_threshold': 'Critical threshold must be between 60% and 97%.',
    'emergency_threshold': 'Emergency threshold must be between 70% and 99%.',
}

_cache: Dict[str, Any] = {}
_cache_time: float = 0
CACHE_TTL = 10.0  # seconds


def _cast_value(val_str: Any, target_type: type) -> Any:
    if target_type == bool:
        if isinstance(val_str, bool):
            return val_str
        return str(val_str).strip().lower() in ('true', '1', 'yes', 't')
    elif target_type == int:
        return int(val_str)
    elif target_type == float:
        return float(val_str)
    return str(val_str) if val_str is not None else ''


def _refresh_cache_if_needed():
    global _cache, _cache_time
    if time.time() - _cache_time < CACHE_TTL and _cache:
        return

    try:
        conn = engine.raw_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT setting_key, setting_value FROM storage_settings")
        rows = cursor.fetchall()
        cursor.close()
        conn.close()

        new_cache = {}
        for row in rows:
            k, v = row[0], row[1]
            if k in DEFAULT_SETTINGS:
                target_type = DEFAULT_SETTINGS[k][1]
                try:
                    new_cache[k] = _cast_value(v, target_type)
                except (ValueError, TypeError):
                    new_cache[k] = DEFAULT_SETTINGS[k][0]
            else:
                new_cache[k] = v

        # Add missing defaults
        for k, (default_val, _) in DEFAULT_SETTINGS.items():
            if k not in new_cache:
                new_cache[k] = default_val

        _cache = new_cache
        _cache_time = time.time()
    except Exception as e:
        logger.warning(f"Error fetching storage_settings from DB: {e}. Using cached/default values.")
        if not _cache:
            _cache = {k: v[0] for k, v in DEFAULT_SETTINGS.items()}


def get_setting(key: str, default: Optional[Any] = None) -> Any:
    """Retrieve a single typed setting value."""
    _refresh_cache_if_needed()
    if key in _cache:
        return _cache[key]
    if key in DEFAULT_SETTINGS:
        return DEFAULT_SETTINGS[key][0]
    return default


def get_all_settings() -> Dict[str, Any]:
    """Retrieve all storage settings as a dictionary."""
    _refresh_cache_if_needed()
    result = {}
    for k, (default_val, _) in DEFAULT_SETTINGS.items():
        result[k] = _cache.get(k, default_val)
    return result


def validate_settings(settings_to_update: Dict[str, Any], current_settings: Optional[Dict[str, Any]] = None) -> Tuple[bool, Optional[str]]:
    """
    Validate individual values and cross-field relationships.
    Returns (is_valid, error_message).
    """
    merged = dict(current_settings or get_all_settings())
    merged.update(settings_to_update)

    for k, v in settings_to_update.items():
        if k in VALIDATION_RULES:
            try:
                if not VALIDATION_RULES[k](v):
                    return False, ERROR_MESSAGES.get(k, f"Invalid value for {k}")
            except (ValueError, TypeError):
                return False, f"Invalid value format for {k}"

        if k == 'archive_storage_path':
            path_str = str(v).strip()
            if path_str:
                try:
                    p = Path(path_str)
                    # Must be a syntactically valid path
                    if not p.is_absolute():
                        return False, "Archive storage path must be an absolute path (or left empty for default)."
                except Exception as e:
                    return False, f"Invalid archive storage path: {e}"

    # Cross-field validation: warning < critical < emergency
    try:
        w = int(merged.get('warning_threshold', 80))
        c = int(merged.get('critical_threshold', 90))
        e = int(merged.get('emergency_threshold', 95))
        if not (w < c < e):
            return False, f"Threshold hierarchy violation: Warning ({w}%) must be less than Critical ({c}%), which must be less than Emergency ({e}%)."
    except (ValueError, TypeError):
        return False, "Invalid threshold values."

    return True, None


def update_settings(new_settings: Dict[str, Any], updated_by: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """
    Validate and persist storage settings to database with audit logging.
    """
    current = get_all_settings()
    is_valid, err = validate_settings(new_settings, current)
    if not is_valid:
        return False, err

    global _cache, _cache_time
    conn = None
    archive_locked = False
    activate = None
    try:
        conn = engine.raw_connection()
        cursor = conn.cursor()

        if ('archive_storage_path' in new_settings
                and new_settings['archive_storage_path'] != current['archive_storage_path']):
            from modules.installation import prepare_archive_change
            cursor.execute("SELECT GET_LOCK('icapture_maintenance', 0)")
            archive_locked = cursor.fetchone()[0] == 1
            if not archive_locked:
                raise ValueError('Wait for maintenance to finish before changing archive storage.')
            activate = prepare_archive_change(cursor, new_settings['archive_storage_path'])

        changes = []
        for k, v in new_settings.items():
            if k not in DEFAULT_SETTINGS:
                continue

            target_type = DEFAULT_SETTINGS[k][1]
            typed_val = _cast_value(v, target_type)
            str_val = str(typed_val).lower() if isinstance(typed_val, bool) else str(typed_val)
            old_val = current.get(k)

            cursor.execute("""
                INSERT INTO storage_settings (setting_key, setting_value, updated_by, updated_at)
                VALUES (%s, %s, %s, NOW())
                ON DUPLICATE KEY UPDATE
                    setting_value = VALUES(setting_value),
                    updated_by = VALUES(updated_by),
                    updated_at = NOW()
            """, (k, str_val, updated_by))

            if old_val != typed_val:
                changes.append((k, old_val, typed_val))

        # Write audit logs for changed settings
        for k, old_v, new_v in changes:
            cursor.execute("""
                INSERT INTO audit_logs (admin_user, action, target_type, details, created_at)
                VALUES (%s, 'settings_changed', 'settings', %s, NOW())
            """, (
                updated_by,
                json.dumps({
                    'setting_key': k,
                    'old_value': old_v,
                    'new_value': new_v
                })
            ))

        conn.commit()
        if activate:
            activate()
        cursor.close()

        # Invalidate cache
        _cache.update({k: _cast_value(v, DEFAULT_SETTINGS[k][1]) for k, v in new_settings.items() if k in DEFAULT_SETTINGS})
        _cache_time = time.time()
        logger.info(f"Updated storage settings by {updated_by}: {list(new_settings.keys())}")
        return True, None
    except Exception as e:
        if conn:
            try:
                conn.rollback()
            except:
                pass
        logger.error(f"Failed to update storage settings: {e}")
        return False, str(e)
    finally:
        if conn is not None:
            # A named MySQL lock survives rollback and pool return. Discard its session.
            if archive_locked:
                conn.invalidate()
            conn.close()
