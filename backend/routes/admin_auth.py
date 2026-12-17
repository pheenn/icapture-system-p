"""
Admin Authentication Routes
Handles admin login, logout, session check, and password change for the main dashboard.
"""

from flask import Blueprint, current_app, jsonify, request, session
from utils.logger import get_logger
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

        if current_app.extensions['admin_account'].login(username, password):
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
        account = current_app.extensions.get('admin_account')
        return jsonify({
            'authenticated': True,
            'reader_scope': account.reader_scope if account else None,
            'username': session.get('admin_username', 'admin'),
            'role': session.get('admin_role', 'admin'),
            'csrf_token': get_csrf_token()
        })
    return jsonify({'authenticated': False}), 401

@admin_auth_bp.route('/change-password', methods=['POST'])
@admin_required
@csrf_protect
def change_password():
    """Persist an intentional credential change and retire previous sessions."""
    try:
        data = request.get_json()
        current_password = data.get('current_password', '')
        new_password = data.get('new_password', '')
        new_username = data.get('new_username', '').strip()

        if not current_password or not new_password:
            return jsonify({'success': False, 'error': 'Current and new password required'}), 400

        if len(new_password) < 6:
            return jsonify({'success': False, 'error': 'New password must be at least 6 characters'}), 400

        account = current_app.extensions['admin_account']
        if not account.change(current_password, new_password, new_username):
            return jsonify({'success': False, 'error': 'Current password is incorrect'}), 401
        logger.info("Admin credentials updated")
        return jsonify(success=True, message='Credentials updated successfully',
                       csrf_token=get_csrf_token(), reader_scope=account.reader_scope)
    except Exception as e:
        logger.error(f"Change password error: {e}")
        return jsonify({'success': False, 'error': 'System error'}), 500
