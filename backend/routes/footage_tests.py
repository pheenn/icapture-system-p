"""Admin-only footage tests. Original uploads are never served."""
from flask import Blueprint, Response, abort, current_app, jsonify, request, send_file
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import RequestEntityTooLarge

from modules.footage import TestBusy, UploadTooLarge
from modules.footage_player import InvalidVideo
from utils.auth import admin_required, csrf_protect

footage_bp = Blueprint('footage', __name__, url_prefix='/api/footage-tests')


def service():
    return current_app.extensions['footage_tests']


@footage_bp.errorhandler(SQLAlchemyError)
def database_error(error):
    current_app.logger.exception('Footage database unavailable')
    return jsonify(success=False, error='Test storage is unavailable. Check the database and apply the footage table migration.'), 503


@footage_bp.errorhandler(TestBusy)
def busy(error):
    return jsonify(success=False, error=str(error)), 409


@footage_bp.errorhandler(RequestEntityTooLarge)
@footage_bp.errorhandler(UploadTooLarge)
def too_large(error):
    return jsonify(success=False, error='The upload exceeds the configured file size limit.'), 413


@footage_bp.route('', methods=['GET'])
@admin_required
def history():
    return jsonify(success=True, data=service().store.read(), max_bytes=current_app.config['FOOTAGE_MAX_BYTES'])


@footage_bp.get('/replay')
@admin_required
def replay():
    runs = service().store.read()
    latest = next((run for run in runs if run['progress'].get('replay')), None)
    busy = any(not run['finished_at'] and run['status'] in ('preparing', 'running', 'exporting')
               for run in runs)
    return jsonify(success=True, selection=service().replay_selection(), run=latest,
                   dual={role: service().replay_selection(role) for role in ('helmet', 'plate')},
                   busy=busy, max_bytes=current_app.config['FOOTAGE_MAX_BYTES'])


@footage_bp.post('/replay/video')
@admin_required
@csrf_protect
def choose_replay_video():
    limit = current_app.config['FOOTAGE_MAX_BYTES']
    request.max_content_length = limit + 1024 * 1024
    upload = request.files.get('video')
    if upload is None and request.form.get('default') != '1':
        return jsonify(success=False, error='Choose a video file.'), 400
    try:
        role = request.form.get('role', 'single')
        return jsonify(success=True, role=role, selection=service().choose_replay(upload, limit, role))
    except InvalidVideo as exc:
        return jsonify(success=False, error=str(exc)), 422
    except OSError:
        return jsonify(success=False, error='Could not save this video. Check free disk space.'), 507


@footage_bp.post('/replay/sync')
@admin_required
@csrf_protect
def sync_replay():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(success=False, error='Choose both videos before syncing.'), 400
    try:
        timing = service().sync_replay(body.get('version'), body.get('plate_version'))
        return jsonify(success=True, timing=timing)
    except InvalidVideo as exc:
        return jsonify(success=False, error=str(exc)), 422
    except OSError:
        return jsonify(success=False, error='Could not read the audio. Enter both sync times instead.'), 422


@footage_bp.post('/replay/start')
@admin_required
@csrf_protect
def start_replay():
    body = request.get_json(silent=True)
    if (not isinstance(body, dict) or not isinstance(body.get('version'), str)
            or body.get('mode', 'single') not in ('single', 'dual')):
        return jsonify(success=False, error='Select a video and try again.'), 400
    try:
        key = service().submit(None, current_app.config['FOOTAGE_MAX_BYTES'],
                               replay_version=body['version'],
                               dual=body if body.get('mode') == 'dual' else None)
    except InvalidVideo as exc:
        return jsonify(success=False, error=str(exc)), 422
    except OSError:
        return jsonify(success=False, error='Could not prepare your video. Check the file and disk space.'), 507
    return jsonify(success=True, data={'id': key}), 202


@footage_bp.get('/<key>/stream')
@admin_required
def replay_stream(key):
    svc = service()
    with svc.lock:
        camera = svc.replay_plate if request.args.get('camera') == 'plate' else svc.replay_camera
        if svc.active != key or camera is None:
            abort(404)
    return Response(camera.mjpeg_frames(), mimetype='multipart/x-mixed-replace; boundary=frame',
                    headers={'Cache-Control': 'private, no-store', 'X-Accel-Buffering': 'no'})


@footage_bp.route('', methods=['POST'])
@admin_required
@csrf_protect
def upload():
    limit = current_app.config['FOOTAGE_MAX_BYTES']
    request.max_content_length = limit + 1024 * 1024  # Allow multipart headers; enforce exact file limit when saving.
    video = request.files.get('video')
    if video is None:
        return jsonify(success=False, error='Choose a video file.'), 400
    try:
        key = service().submit(video, limit)
    except InvalidVideo as exc:
        return jsonify(success=False, error=str(exc)), 422
    except OSError:
        current_app.logger.exception('Unable to save footage upload')
        return jsonify(success=False, error='Unable to save the upload. Check available disk space.'), 507
    return jsonify(success=True, data={'id': key}), 202


@footage_bp.get('/<key>')
@admin_required
def detail(key):
    run = service().store.read(key)
    if not run:
        abort(404)
    return jsonify(success=True, data=run)


@footage_bp.post('/<key>/cancel')
@admin_required
@csrf_protect
def cancel(key):
    service().cancel(key)
    return jsonify(success=True)


@footage_bp.delete('/<key>')
@admin_required
@csrf_protect
def delete(key):
    try:
        service().delete(key)
    except KeyError:
        abort(404)
    return jsonify(success=True)


@footage_bp.get('/<key>/media/<name>')
@admin_required
def media(key, name):
    try:
        item = service().media(key, name)
    except KeyError:
        abort(404)
    if isinstance(item, bytes):
        response = Response(item, mimetype='image/jpeg')
    else:
        # Snapshots fit in memory. Release Windows file handles immediately after reading them.
        try:
            response = (Response(item.read_bytes(), mimetype='image/jpeg') if name.endswith('.jpg')
                        else send_file(item, conditional=True))
        except FileNotFoundError:
            abort(404)
    response.headers['Cache-Control'] = 'private, no-store'
    return response
