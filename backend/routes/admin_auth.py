"""
Admin Authentication Routes
Handles admin login, logout, session check, and password change for the main dashboard.
"""

from flask import Blueprint, jsonify, request, session
from utils.logger import get_logger
from config import ADMIN_CREDENTIALS
from utils.auth import admin_required, csrf_protect, get_csrf_token

logger = get_logger('admin_auth')
admin_auth_bp = Blueprint('admin_auth', __name__, url_prefix='/api/admin')

@admin_auth_bp.route('/login', methods=['POST'])
def admin_login():
    """Authenticate admin user"""
    try:
        data = request.get_json()
        username = data.get('username', '').strip()
        password = data.get('password', '')

        if not username or not password:
            return jsonify({'success': False, 'error': 'Username and password required'}), 400

        if username == ADMIN_CREDENTIALS['username'] and password == ADMIN_CREDENTIALS['password']:
            session.clear()
            session['admin_logged_in'] = True
            session['admin_username'] = username
            session['admin_role'] = 'admin'
            logger.info(f"Admin logged in: {username}")
            return jsonify({
                'success': True,
                'username': username,
                'role': 'admin',
                'csrf_token': get_csrf_token()
            })
        else:
            logger.warning(f"Failed admin login attempt: {username}")
            return jsonify({'success': False, 'error': 'Invalid username or password'}), 401

    except Exception as e:
        logger.error(f"Admin login error: {e}")
        return jsonify({'success': False, 'error': 'System error during login'}), 500

@admin_auth_bp.route('/logout', methods=['POST'])
@admin_required
@csrf_protect
def admin_logout():
    """End admin session"""
    username = session.get('admin_username', 'unknown')
    session.clear()
    logger.info(f"Admin logged out: {username}")
    return jsonify({'success': True, 'message': 'Logged out successfully'})

@admin_auth_bp.route('/check-session', methods=['GET'])
def check_admin_session():
    """Verify if admin is logged in"""
    if session.get('admin_logged_in'):
        return jsonify({
            'authenticated': True,
            'username': session.get('admin_username', 'admin'),
            'role': session.get('admin_role', 'admin'),
            'csrf_token': get_csrf_token()
        })
    return jsonify({'authenticated': False}), 401

@admin_auth_bp.route('/change-password', methods=['POST'])
@admin_required
@csrf_protect
def change_password():
    """Change admin password (runtime only - resets on restart)"""
    try:
        data = request.get_json()
        current_password = data.get('current_password', '')
        new_password = data.get('new_password', '')
        new_username = data.get('new_username', '').strip()

        if not current_password or not new_password:
            return jsonify({'success': False, 'error': 'Current and new password required'}), 400

        if len(new_password) < 6:
            return jsonify({'success': False, 'error': 'New password must be at least 6 characters'}), 400

        if current_password != ADMIN_CREDENTIALS['password']:
            return jsonify({'success': False, 'error': 'Current password is incorrect'}), 401

        # Update credentials in memory (resets on server restart)
        ADMIN_CREDENTIALS['password'] = new_password
        if new_username:
            ADMIN_CREDENTIALS['username'] = new_username
            session['admin_username'] = new_username

        logger.info("Admin credentials updated")
        return jsonify({'success': True, 'message': 'Credentials updated successfully'})

    except Exception as e:
        logger.error(f"Change password error: {e}")
        return jsonify({'success': False, 'error': 'System error'}), 500
