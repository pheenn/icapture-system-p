"""
Violations API Routes for iCapture System
CRUD operations for violation records
"""

from flask import Blueprint, request, jsonify, session
from datetime import datetime
import re
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).parent.parent))

from modules.database import get_database
from modules.citation_photos import approve_review, PhotoReviewError
from modules.db_pool import execute_query
from utils.logger import get_logger
from utils.auth import admin_required, csrf_protect

logger = get_logger('routes_violations')

violations_bp = Blueprint('violations', __name__, url_prefix='/api/violations')

def date_filters(args):
    bounds = {}
    if args.get('date_from'):
        bounds['date_from'] = datetime.strptime(args['date_from'], '%Y-%m-%d')
    if args.get('date_to'):
        last_day = datetime.strptime(args['date_to'], '%Y-%m-%d').date()
        bounds['date_to'] = datetime.combine(last_day, datetime.max.time())
    if len(bounds) == 2 and bounds['date_from'] > bounds['date_to']:
        raise ValueError('The end date must be on or after the start date.')
    return bounds


@violations_bp.route('/', methods=['GET'])
@admin_required
def get_violations():
    """
    Get list of violations with optional filters
    Query params:
        - status: pending|verified|dismissed|issued (dismissed is excluded by default)
        - plate_number: partial match
        - date_from: YYYY-MM-DD
        - date_to: YYYY-MM-DD
        - location: camera location
        - type: no_helmet|improper_helmet
        - limit: max records (default 20)
        - offset: pagination offset (default 0)
    """
    try:
        db = get_database()
        
        # Build filters
        filters = date_filters(request.args)
        
        if request.args.get('status'):
            filters['status'] = request.args.get('status')
        
        if request.args.get('plate_number'):
            filters['plate_number'] = request.args.get('plate_number')
        
        if request.args.get('location'):
            filters['camera_location'] = request.args.get('location')
        
        if request.args.get('type'):
            filters['violation_type'] = request.args.get('type')
        
        # Pagination
        limit = int(request.args.get('limit', 20))
        offset = int(request.args.get('offset', 0))
        
        if limit < 1 or offset < 0:
            raise ValueError
        # Fetch violations
        violations = db.get_violations(filters, limit, offset)
        
        # Convert datetime objects to strings for JSON serialization
        for v in violations:
            for key in ['violation_datetime', 'created_at', 'updated_at']:
                if key in v and v[key]:
                    v[key] = v[key].isoformat() if isinstance(v[key], datetime) else str(v[key])
        
        return jsonify({
            'success': True,
            'data': violations,
            'count': len(violations),
            'limit': limit,
            'offset': offset
        }), 200
    except ValueError:
        return jsonify(success=False, error='Choose valid dates and pagination values.'), 400
    except Exception as e:
        logger.error(f"Error fetching violations: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@violations_bp.get('/locations')
@admin_required
def locations():
    rows = execute_query("SELECT DISTINCT camera_location FROM violations WHERE camera_location <> '' ORDER BY camera_location")
    return jsonify(success=True, data=[row['camera_location'] for row in rows])


@violations_bp.route('/<int:violation_id>', methods=['GET'])
@admin_required
def get_violation(violation_id):
    """Get single violation by ID"""
    try:
        db = get_database()
        violation = db.get_violation_by_id(violation_id)
        
        if not violation:
            return jsonify({'success': False, 'error': 'Violation not found'}), 404
        
        # Convert datetime objects
        for key in ['violation_datetime', 'created_at', 'updated_at']:
            if key in violation and violation[key]:
                violation[key] = violation[key].isoformat() if isinstance(violation[key], datetime) else str(violation[key])
        
        return jsonify({'success': True, 'data': violation}), 200
    except Exception as e:
        logger.error(f"Error fetching violation {violation_id}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@violations_bp.route('/<int:violation_id>', methods=['PUT'])
@admin_required
@csrf_protect
def update_violation(violation_id):
    """
    Update violation status, notes, or a manually verified plate number.
    Body: {
        "status": "pending|verified|dismissed|issued" (optional),
        "previous_status": "status shown to the reviewer" (optional),
        "notes": "optional notes",
        "plate_number": "manually verified plate" (optional)
    }
    """
    try:
        data = request.get_json()
        
        if not data or not any(key in data for key in ('status', 'notes', 'plate_number')):
            return jsonify({'success': False, 'error': 'No update fields supplied'}), 400

        db = get_database()
        violation = db.get_violation_by_id(violation_id)
        if not violation:
            return jsonify({'success': False, 'error': 'Violation not found'}), 404

        previous_status = violation.get('status')
        if 'previous_status' in data and data['previous_status'] != previous_status:
            return jsonify(success=False, error='The status changed. Check the latest decision.'), 409
        if previous_status == 'dismissed' and (
                'plate_number' in data or data.get('status') in ('verified', 'issued')):
            return jsonify(success=False, error='Restore this citation to Pending Review first.'), 409

        update_plate = 'plate_number' in data
        plate_number = violation.get('plate_number')
        if update_plate:
            if (data.get('confirm_plate') is not True or 'status' in data or 'notes' in data
                    or not isinstance(data.get('plate_number'), str)):
                return jsonify(success=False, error='Confirm the plate separately before photo approval.'), 400
            if (violation.get('status') == 'issued' or violation.get('has_citation_photo')
                    or data.get('previous_plate') != plate_number):
                return jsonify(success=False, error='This record changed. Reopen it before confirming.'), 409
            plate_number = re.sub(r'[ -]', '', data['plate_number'].upper())
            if not re.fullmatch(r'[A-Z0-9]{5,8}', plate_number):
                return jsonify({
                    'success': False,
                    'error': 'Plate number must contain 5 to 8 letters or digits'
                }), 400

            if not db.confirm_plate(violation_id, plate_number, session.get('admin_username', 'admin'),
                                    violation.get('plate_number')):
                return jsonify(success=False, error='Reopen this record before confirming the plate.'), 409
            return jsonify(success=True, plate_number=plate_number)

        status = data.get('status')
        if status not in (None, 'pending', 'verified', 'dismissed', 'issued'):
            return jsonify({'success': False, 'error': 'Invalid status'}), 400
        if status in ('verified', 'issued') and not plate_number:
            return jsonify({
                'success': False,
                'error': 'Verify and save the plate number before issuing a citation'
            }), 400

        if status in ('verified', 'issued'):
            digest = data.get('reviewed_photo')
            if (data.get('photo_approved') is not True or not isinstance(digest, str)
                    or not re.fullmatch('[a-f0-9]{64}', digest)):
                return jsonify(success=False, error='Inspect and approve the rider photo first.'), 400
            try:
                approve_review(violation_id, status, digest, data.get('reviewed_plate'),
                               session.get('admin_username', 'admin'),
                               notes=data.get('notes'))
            except PhotoReviewError as exc:
                return jsonify(success=False, error=str(exc)), 409
        else:
            updated = db.update_violation(
                violation_id, previous_status=previous_status, admin_user=session.get('admin_username', 'admin'),
                status=status, notes=data.get('notes'))
            if not updated:
                return jsonify(success=False, error='The status changed. Check the latest decision.'), 409
        return jsonify({'success': True, 'message': 'Violation updated'}), 200
    except Exception as e:
        logger.error(f"Error updating violation {violation_id}: {e}")
        return jsonify(success=False, error='Could not save the changes. Reopen the record and try again.'), 500

@violations_bp.route('/search', methods=['GET'])
@admin_required
def search_violations():
    """
    Search violations by plate number
    Query param: q (search query)
    """
    try:
        query = request.args.get('q', '').strip()
        
        if not query:
            return jsonify({'success': False, 'error': 'Search query required'}), 400
        
        db = get_database()
        filters = {'plate_number': query}
        if request.args.get('status'):
            filters['status'] = request.args['status']
        violations = db.get_violations(filters, limit=50)
        
        # Convert datetime objects
        for v in violations:
            for key in ['violation_datetime', 'created_at', 'updated_at']:
                if key in v and v[key]:
                    v[key] = v[key].isoformat() if isinstance(v[key], datetime) else str(v[key])
        
        return jsonify({
            'success': True,
            'data': violations,
            'count': len(violations),
            'query': query
        }), 200
    except Exception as e:
        logger.error(f"Error searching violations: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@violations_bp.route('/stats', methods=['GET'])
@admin_required
def get_stats():
    """
    Get violation statistics
    Query params:
        - date_from: YYYY-MM-DD
        - date_to: YYYY-MM-DD
    """
    try:
        db = get_database()
        
        stats = db.get_statistics(**date_filters(request.args))
        
        return jsonify({'success': True, 'data': stats}), 200
    except ValueError:
        return jsonify(success=False, error='Choose a valid date range.'), 400
    except Exception as e:
        logger.error(f"Error fetching statistics: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500
