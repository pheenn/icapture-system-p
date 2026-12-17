"""
Storage API Routes for iCapture System
Provides storage monitoring status, historical statistics, settings management,
manual maintenance triggers, audit trail, evidence preservation/review controls,
and secure logical evidence serving.
"""

from functools import wraps
from flask import Blueprint, jsonify, request, session, send_from_directory, abort, Response
from datetime import datetime
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

from config import EVIDENCE_STORAGE_CONFIG
from modules import storage_settings
from modules import evidence_manager
from modules import maintenance
from modules.citation_photos import PhotoReviewError, rider_photo
from modules.database import get_database
from utils.logger import get_logger
from utils.auth import admin_required as evidence_admin_required

logger = get_logger('routes_storage')

storage_bp = Blueprint('storage', __name__, url_prefix='/api')


def admin_required(f):
    """Decorator ensuring request is made by an authenticated admin."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('admin_logged_in'):
            return jsonify({'success': False, 'error': 'Admin authentication required'}), 401
        return f(*args, **kwargs)
    return decorated


# ============================================
# Storage Status & Metrics
# ============================================

@storage_bp.route('/storage/status', methods=['GET'])
@admin_required
def get_storage_status():
    """
    Returns filesystem-measured disk and ICapture evidence directory metrics,
    warning status, thresholds, and calendar-day forecast.
    """
    try:
        phys_status = evidence_manager.get_physical_storage_status()
        forecast = maintenance.calculate_storage_forecast()

        return jsonify({
            'success': True,
            'disk': phys_status['disk'],
            'icapture': phys_status['icapture'],
            'thresholds': phys_status['thresholds'],
            'warning_level': phys_status['warning_level'],
            'preserve_new': EVIDENCE_STORAGE_CONFIG['preserve_all_evidence'],
            'auto_archive': storage_settings.get_setting('auto_archive_enabled'),
            'auto_cleanup': storage_settings.get_setting('auto_cleanup_enabled'),
            'forecast': forecast,
            'archive_on_different_volume': maintenance.is_archive_on_different_volume()
        }), 200
    except Exception as e:
        logger.error(f"Error fetching storage status: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@storage_bp.route('/storage/statistics', methods=['GET'])
@admin_required
def get_storage_statistics():
    """Returns database-derived historical storage metrics and monthly generation."""
    try:
        metrics = maintenance.get_historical_storage_metrics()
        return jsonify({'success': True, 'data': metrics}), 200
    except Exception as e:
        logger.error(f"Error fetching storage statistics: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================
# Storage Settings
# ============================================

@storage_bp.route('/storage/settings', methods=['GET'])
@admin_required
def get_settings():
    """Returns all storage management settings."""
    try:
        settings_dict = storage_settings.get_all_settings()
        return jsonify({'success': True, 'data': settings_dict}), 200
    except Exception as e:
        logger.error(f"Error reading storage settings: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@storage_bp.route('/storage/settings', methods=['PUT'])
@admin_required
def update_settings():
    """Validates and updates storage management settings with audit logging."""
    try:
        payload = request.get_json() or {}
        admin_user = session.get('admin_username', 'admin')

        ok, err = storage_settings.update_settings(payload, updated_by=admin_user)
        if not ok:
            return jsonify({'success': False, 'error': err}), 400

        return jsonify({
            'success': True,
            'message': 'Storage settings updated successfully',
            'data': storage_settings.get_all_settings()
        }), 200
    except Exception as e:
        logger.error(f"Error updating storage settings: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================
# Maintenance Triggers
# ============================================

@storage_bp.route('/storage/archive', methods=['POST'])
@admin_required
def trigger_archive():
    """Manually triggers archival of eligible active evidence."""
    try:
        res = maintenance.run_maintenance_with_lock(scheduled=False, mode='archive_only')
        if not res.get('success'):
            return jsonify(res), 409 if 'currently running' in res.get('error', '') else 500
        return jsonify(res), 200
    except Exception as e:
        logger.error(f"Manual archive error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@storage_bp.route('/storage/cleanup', methods=['POST'])
@admin_required
def trigger_cleanup():
    """Manually triggers recoverable cleanup of expired evidence."""
    try:
        res = maintenance.run_maintenance_with_lock(scheduled=False, mode='cleanup_only')
        if not res.get('success'):
            return jsonify(res), 409 if 'currently running' in res.get('error', '') else 500
        return jsonify(res), 200
    except Exception as e:
        logger.error(f"Manual cleanup error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@storage_bp.route('/storage/inspect', methods=['POST'])
@storage_bp.route('/storage/reconcile', methods=['POST'])
@admin_required
def trigger_reconcile():
    """Manually triggers storage reconciliation between filesystem and database."""
    try:
        res = maintenance.run_maintenance_with_lock(scheduled=False, mode='reconcile_only')
        if not res.get('success'):
            return jsonify(res), 409 if 'currently running' in res.get('error', '') else 500
        return jsonify(res), 200
    except Exception as e:
        logger.error(f"Manual reconcile error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================
# Audit Trail
# ============================================

@storage_bp.route('/storage/audit-log', methods=['GET'])
@admin_required
def get_audit_trail():
    """Returns paginated audit log entries with optional action/target filters."""
    try:
        limit = min(int(request.args.get('limit', 50)), 200)
        offset = max(int(request.args.get('offset', 0)), 0)
        action = request.args.get('action')
        target_type = request.args.get('target_type')

        db = get_database()
        logs = db.get_audit_logs(limit=limit, offset=offset, action=action, target_type=target_type)

        for item in logs:
            if 'created_at' in item and isinstance(item['created_at'], datetime):
                item['created_at'] = item['created_at'].isoformat()

        return jsonify({
            'success': True,
            'data': logs,
            'count': len(logs),
            'limit': limit,
            'offset': offset
        }), 200
    except Exception as e:
        logger.error(f"Error fetching audit trail: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================
# Preservation & Review Controls
# ============================================

@storage_bp.route('/violations/<int:violation_id>/preserve', methods=['POST'])
@admin_required
def preserve_violation(violation_id: int):
    """Enables preservation on violation record using deterministic row locking."""
    try:
        admin_user = session.get('admin_username', 'admin')
        db = get_database()
        ok, code, msg = db.set_preservation(violation_id, is_preserved=True, admin_user=admin_user)
        return jsonify({'success': ok, 'message' if ok else 'error': msg}), code
    except Exception as e:
        logger.error(f"Error preserving violation {violation_id}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@storage_bp.route('/violations/<int:violation_id>/preserve', methods=['DELETE'])
@admin_required
def unpreserve_violation(violation_id: int):
    """Removes preservation from violation record."""
    try:
        admin_user = session.get('admin_username', 'admin')
        db = get_database()
        ok, code, msg = db.set_preservation(violation_id, is_preserved=False, admin_user=admin_user)
        return jsonify({'success': ok, 'message' if ok else 'error': msg}), code
    except Exception as e:
        logger.error(f"Error unpreserving violation {violation_id}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@storage_bp.route('/violations/<int:violation_id>/review', methods=['POST'])
@admin_required
def review_violation(violation_id: int):
    """Marks violation as under review using deterministic row locking."""
    try:
        admin_user = session.get('admin_username', 'admin')
        db = get_database()
        ok, code, msg = db.set_under_review(violation_id, is_under_review=True, admin_user=admin_user)
        return jsonify({'success': ok, 'message' if ok else 'error': msg}), code
    except Exception as e:
        logger.error(f"Error marking violation under review {violation_id}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@storage_bp.route('/violations/<int:violation_id>/review', methods=['DELETE'])
@admin_required
def unreview_violation(violation_id: int):
    """Clears under review flag on violation record."""
    try:
        admin_user = session.get('admin_username', 'admin')
        db = get_database()
        ok, code, msg = db.set_under_review(violation_id, is_under_review=False, admin_user=admin_user)
        return jsonify({'success': ok, 'message' if ok else 'error': msg}), code
    except Exception as e:
        logger.error(f"Error clearing review on violation {violation_id}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================
# Logical Evidence Serving Mechanism
# ============================================

@storage_bp.route('/evidence/<int:violation_id>/<string:image_type>', methods=['GET'])
@evidence_admin_required
def serve_evidence_file(violation_id: int, image_type: str):
    """
    Secure logical evidence serving route.
    Maps logical violation ID and image type ('rider', 'plate') to authoritative physical storage,
    validating allowed storage roots and preventing path traversal.
    All evidence requires admin authentication.
    """
    if image_type in ('rider', 'face'):
        try:
            slot = None
            if 'view' in request.args:
                slot = request.args.get('view', type=int)
                if slot is None or slot < 1:
                    abort(404)
            data, digest = rider_photo(violation_id, slot)
        except PhotoReviewError:
            abort(404)
        return Response(data, mimetype='image/jpeg', headers={
            'X-Photo-SHA256': digest, 'Cache-Control': 'private, no-store'})
    resolved_path, status, error_reason = evidence_manager.resolve_evidence_file(violation_id, image_type)

    if error_reason:
        if "Access denied" in error_reason:
            abort(403)
        abort(404)

    if not resolved_path or not resolved_path.is_file():
        abort(404)

    return send_from_directory(
        str(resolved_path.parent),
        resolved_path.name,
        mimetype='image/jpeg'
    )
