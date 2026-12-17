"""
LTO Database Routes
API endpoints for LTO vehicle lookup and transaction history
"""

from flask import Blueprint, jsonify, request, session
import re
import secrets
from datetime import datetime
from utils.logger import get_logger
from modules.database import get_database
from utils.auth import admin_required, csrf_protect

logger = get_logger('lto_routes')
lto_bp = Blueprint('lto', __name__, url_prefix='/api/lto')

@lto_bp.post('/violations/<int:violation_id>/lookup')
@admin_required
@csrf_protect
def lookup_vehicle(violation_id):
    """
    Look up vehicle information from LTO database
    Returns: owner info, registration status, document completeness
    """
    try:
        db = get_database()
        violation = db.get_violation_by_id(violation_id)
        if not violation:
            return jsonify(success=False, error='Violation not found'), 404
        plate_number = violation.get('plate_number')
        if (not plate_number or (not violation.get('plate_confirmed_at')
                and violation.get('status') not in ('verified', 'issued'))):
            return jsonify(success=False, error='Confirm the plate before looking up an owner.'), 409
        if (request.get_json(silent=True) or {}).get('confirmed_plate') != plate_number:
            return jsonify(success=False, error='Reopen the incident to check its current plate.'), 409
        normalized_plate = re.sub(
            r'[^A-Z0-9]', '', str(plate_number or '').upper())
        
        if not db.execute_query("SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() "
                                "AND table_name='lto_owner_lookup'", fetch_mode='one'):
            return jsonify(success=False, error='The simulated LTO database is unavailable.'), 503
        query = """
            SELECT 
                plate_number,
                owner_name,
                owner_address,
                owner_contact,
                owner_email,
                contact_verified,
                vehicle_make,
                vehicle_model,
                vehicle_color,
                registration_status,
                registration_expiry,
                is_fully_registered,
                has_or_cr,
                has_drivers_license,
                has_insurance,
                has_emission_test,
                total_violations,
                total_unpaid_fines,
                last_violation_date,
                validity_status,
                document_status
            FROM lto_owner_lookup
            WHERE REPLACE(REPLACE(UPPER(plate_number), '-', ''), ' ', '') = :plate
        """

        result = db.execute_query(
            query, {'plate': normalized_plate}, fetch_mode='one')

        owner = result or {}
        changed = db.execute_query(
            """UPDATE violations SET lto_owner_name=:owner, lto_lookup_status=:lookup,
               lto_document_status=:docs, lto_has_unpaid_fines=:unpaid
               WHERE id=:id AND plate_number=:plate""",
            dict(id=violation_id, plate=plate_number, owner=owner.get('owner_name'),
                 lookup='found' if result else 'not_found', docs=owner.get('document_status'),
                 unpaid=bool((owner.get('total_unpaid_fines') or 0) > 0)), fetch_mode='none')
        if not changed:
            return jsonify(success=False, error='The plate has changed. Reopen the incident.'), 409
        if result:
            return jsonify({
                'success': True,
                'found': True,
                'data': result
            })
        else:
            return jsonify({
                'success': True,
                'found': False,
                'message': f'No LTO record found for plate {plate_number}'
            })
            
    except Exception as e:
        logger.warning('Simulated lookup unavailable for incident %s (%s)', violation_id, type(e).__name__)
        return jsonify(success=False, error='Simulated LTO lookup unavailable.'), 503


@lto_bp.route('/notifications/<int:violation_id>', methods=['GET'])
@admin_required
def get_notification_history(violation_id):
    """Return simulated notification attempts for one violation."""
    try:
        db = get_database()
        rows = db.execute_query(
            """
            SELECT notification_reference, channel, recipient, delivery_status,
                   provider_name, approved_by, approved_at, sent_at, delivered_at
            FROM violation_notifications
            WHERE violation_id = :violation_id
            ORDER BY created_at DESC
            """,
            {'violation_id': violation_id}, fetch_mode='all')
        for row in rows or []:
            for key in ('approved_at', 'sent_at', 'delivered_at'):
                if isinstance(row.get(key), datetime):
                    row[key] = row[key].isoformat()
        return jsonify({'success': True, 'data': rows or []})
    except Exception as e:
        logger.error('Error loading notification history: %s', e)
        return jsonify({'success': False, 'error': str(e)}), 500


@lto_bp.route('/notifications/<int:violation_id>/send', methods=['POST'])
@admin_required
@csrf_protect
def send_simulated_notification(violation_id):
    """Record a simulated SMS/email after citation approval."""
    try:
        payload = request.get_json(silent=True) or {}
        channel = str(payload.get('channel', '')).lower()
        if channel not in ('sms', 'email'):
            return jsonify({'success': False, 'error': 'Choose SMS or email'}), 400

        db = get_database()
        violation = db.get_violation_by_id(violation_id)
        if not violation:
            return jsonify({'success': False, 'error': 'Violation not found'}), 404
        if violation.get('status') not in ('verified', 'issued'):
            return jsonify({
                'success': False,
                'error': 'Verify the evidence and approve the citation before notifying the owner'
            }), 409
        if not violation.get('plate_number'):
            return jsonify({'success': False, 'error': 'Verified plate number required'}), 409

        normalized_plate = re.sub(
            r'[^A-Z0-9]', '', str(violation['plate_number']).upper())
        owner = db.execute_query(
            """
            SELECT plate_number, owner_name, owner_contact, owner_email,
                   contact_verified
            FROM lto_owner_lookup
            WHERE REPLACE(REPLACE(UPPER(plate_number), '-', ''), ' ', '') = :plate
            LIMIT 1
            """,
            {'plate': normalized_plate}, fetch_mode='one')
        if not owner:
            return jsonify({'success': False, 'error': 'No matching simulated LTO owner found'}), 404
        if not owner.get('contact_verified'):
            return jsonify({'success': False, 'error': 'Owner test contact is not verified'}), 409

        recipient = owner.get('owner_contact') if channel == 'sms' else owner.get('owner_email')
        if not recipient:
            return jsonify({'success': False, 'error': f'No test {channel} recipient available'}), 409

        event_time = violation.get('violation_datetime')
        if isinstance(event_time, datetime):
            event_time = event_time.strftime('%B %d, %Y at %I:%M %p')
        message = (
            'LTO Odiongan TEST NOTICE: A helmet violation associated with '
            f"vehicle {owner['plate_number']} was recorded on {event_time} at "
            f"{violation.get('camera_location')}. Reference: "
            f"{violation.get('violation_code')}. This is a simulated academic notification."
        )
        reference = f"TEST-{secrets.token_hex(6).upper()}"
        approved_by = session.get('admin_username', 'admin')
        db.execute_query(
            """
            INSERT INTO violation_notifications (
                notification_reference, violation_id, plate_number, owner_name,
                channel, recipient, message_body, delivery_status,
                provider_name, provider_response, approved_by, sent_at, delivered_at
            ) VALUES (
                :reference, :violation_id, :plate, :owner, :channel, :recipient,
                :message, 'delivered', 'SIMULATED',
                'Recorded locally; no external message was transmitted',
                :approved_by, NOW(), NOW()
            )
            """,
            {
                'reference': reference, 'violation_id': violation_id,
                'plate': owner['plate_number'], 'owner': owner['owner_name'],
                'channel': channel, 'recipient': recipient, 'message': message,
                'approved_by': approved_by,
            }, fetch_mode='none')

        logger.info('Simulated %s notification %s recorded for violation %s',
                    channel, reference, violation_id)
        return jsonify({
            'success': True,
            'message': f'Simulated {channel.upper()} delivered to test contact',
            'data': {
                'notification_reference': reference,
                'channel': channel,
                'recipient': recipient,
                'delivery_status': 'delivered',
                'provider_name': 'SIMULATED',
                'message_body': message,
            }
        }), 201
    except Exception as e:
        logger.error('Error recording simulated notification: %s', e)
        return jsonify({'success': False, 'error': str(e)}), 500

@lto_bp.route('/transactions/<plate_number>', methods=['GET'])
def get_transactions(plate_number):
    """
    Get transaction history for a vehicle
    """
    try:
        db = get_database()
        
        query = """
            SELECT 
                id,
                transaction_type,
                transaction_date,
                description,
                amount,
                payment_status,
                processed_by
            FROM lto_transactions
            WHERE plate_number = %s
            ORDER BY transaction_date DESC
            LIMIT 20
        """
        
        results = db.execute_query(query, (plate_number,), fetch_mode='all')
        
        return jsonify({
            'success': True,
            'count': len(results),
            'data': results
        })
            
    except Exception as e:
        logger.error(f"Error fetching transactions for {plate_number}: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500

@lto_bp.route('/unpaid-violations', methods=['GET'])
def get_unpaid_violations():
    """
    Get all vehicles with unpaid fines
    """
    try:
        db = get_database()
        
        query = """
            SELECT 
                plate_number,
                owner_name,
                owner_contact,
                total_violations,
                total_unpaid_fines,
                last_violation_date,
                registration_status
            FROM lto_unpaid_violations
        """
        
        results = db.execute_query(query, fetch_mode='all')
        
        return jsonify({
            'success': True,
            'count': len(results),
            'data': results
        })
            
    except Exception as e:
        logger.error(f"Error fetching unpaid violations: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500

@lto_bp.route('/incomplete-registrations', methods=['GET'])
def get_incomplete_registrations():
    """
    Get vehicles with incomplete registration documents
    """
    try:
        db = get_database()
        
        query = """
            SELECT 
                plate_number,
                owner_name,
                owner_contact,
                registration_status,
                missing_document
            FROM lto_incomplete_registrations
        """
        
        results = db.execute_query(query, fetch_mode='all')
        
        return jsonify({
            'success': True,
            'count': len(results),
            'data': results
        })
            
    except Exception as e:
        logger.error(f"Error fetching incomplete registrations: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500

@lto_bp.route('/stats', methods=['GET'])
def get_lto_stats():
    """
    Get summary statistics from LTO database
    """
    try:
        db = get_database()
        
        stats = {}
        
        # Total vehicles
        result = db.execute_query("SELECT COUNT(*) as total FROM lto_vehicles", fetch_mode='one')
        stats['total_vehicles'] = result['total'] if result else 0
        
        # Fully registered
        result = db.execute_query("SELECT COUNT(*) as total FROM lto_vehicles WHERE is_fully_registered = TRUE", fetch_mode='one')
        stats['fully_registered'] = result['total'] if result else 0
        
        # Incomplete papers
        result = db.execute_query("SELECT COUNT(*) as total FROM lto_vehicles WHERE is_fully_registered = FALSE", fetch_mode='one')
        stats['incomplete_papers'] = result['total'] if result else 0
        
        # With unpaid fines
        result = db.execute_query("SELECT COUNT(*) as total FROM lto_vehicles WHERE total_unpaid_fines > 0", fetch_mode='one')
        stats['with_unpaid_fines'] = result['total'] if result else 0
        
        # Total unpaid amount
        result = db.execute_query("SELECT SUM(total_unpaid_fines) as total FROM lto_vehicles", fetch_mode='one')
        stats['total_unpaid_amount'] = float(result['total']) if result and result['total'] else 0.0
        
        return jsonify({
            'success': True,
            'data': stats
        })
            
    except Exception as e:
        logger.error(f"Error fetching LTO stats: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500
