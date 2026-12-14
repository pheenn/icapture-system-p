"""Authenticated RTSP camera registration, health, and safe MJPEG routes."""
from datetime import date
import re, time
import cv2
from flask import Blueprint, Response, jsonify, request, session
from config import PERFORMANCE_CONFIG
from modules.db_pool import execute_query, get_db_session
from sqlalchemy import text
from modules.ip_camera_manager import encrypt_password, validate_private_ip
from utils.logger import get_logger

cameras_bp = Blueprint('cameras', __name__, url_prefix='/api/cameras')
logger = get_logger('routes_cameras')
video_capture_manager = None
ip_camera_manager = None
def set_video_manager(manager):
    global video_capture_manager; video_capture_manager = manager
def set_ip_camera_manager(manager):
    global ip_camera_manager; ip_camera_manager = manager
def _admin(): return session.get('admin_logged_in')
def _public(c): return {k:v for k,v in c.items() if k not in {'password_encrypted','username','stream_url'}}
def _camera(cid): return execute_query('SELECT * FROM cameras WHERE camera_id=:id', {'id':cid}, 'one')
def _pair(pair_id):
    return execute_query('SELECT * FROM cameras WHERE pair_id=:pair_id ORDER BY camera_type DESC', {'pair_id':pair_id}, 'all')
def _validate_pair(d, camera_id=None):
    params={'pair_id':d['pair_id'],'role':d['camera_type'],'camera_id':camera_id or ''}
    duplicate=execute_query('SELECT camera_id FROM cameras WHERE pair_id=:pair_id AND camera_type=:role AND camera_id<>:camera_id LIMIT 1',params,'one')
    if duplicate: raise ValueError(f"{d['pair_id']} already has a camera with this role")
    direction=execute_query('SELECT direction FROM cameras WHERE pair_id=:pair_id AND camera_id<>:camera_id LIMIT 1',params,'one')
    if direction and direction.get('direction') and direction['direction'] != d['direction']:
        raise ValueError(f"All cameras in {d['pair_id']} must use the same direction")
def _payload(old=None):
    x=request.get_json(silent=True) or {}; name=str(x.get('camera_name','')).strip(); loc=str(x.get('location','')).strip(); user=str(x.get('username','')).strip() or (old.get('username','') if old else ''); path=str(x.get('rtsp_path','')).strip().lstrip('/')
    if not all((name,loc,path)): raise ValueError('Camera name, location, and RTSP path are required')
    if not re.fullmatch(r'[A-Za-z0-9_./-]+',path): raise ValueError('RTSP path contains unsupported characters')
    port=int(x.get('rtsp_port',554))
    if not 1<=port<=65535: raise ValueError('RTSP port is invalid')
    stream=x.get('stream_type','main')
    if stream not in ('main','sub'): raise ValueError('Stream type is invalid')
    role=str(x.get('camera_role', old.get('camera_type', 'wide_angle') if old else 'wide_angle')).strip()
    if role not in ('wide_angle','plate'): raise ValueError('Camera role is invalid')
    direction=str(x.get('direction', old.get('direction', '') if old else '')).strip().lower()
    if direction not in ('eastbound','westbound'): raise ValueError('Direction must be eastbound or westbound')
    pair_id=str(x.get('pair_id', old.get('pair_id', '') if old else '')).strip().upper()
    if not re.fullmatch(r'[A-Z0-9_-]{1,30}',pair_id): raise ValueError('Pair ID must contain only letters, numbers, hyphens, or underscores')
    pw=x.get('password','')
    old_password = old.get('password_encrypted') if old else None
    return dict(camera_name=name,location=loc,ip_address=validate_private_ip(str(x.get('ip_address','')).strip()),rtsp_port=port,rtsp_path=path,username=user,stream_type=stream,camera_type=role,direction=direction,pair_id=pair_id,active_status=1 if x.get('active_status',True) else 0,password_encrypted=encrypt_password(pw) if pw else old_password)

def _pair_payload(old_by_role=None, pair_id=None):
    x=request.get_json(silent=True) or {}
    pair_name=str(x.get('pair_name','')).strip()
    location=str(x.get('location','')).strip()
    direction=str(x.get('direction','')).strip().lower()
    if not pair_name or not location: raise ValueError('Pair name and location are required')
    if direction not in ('eastbound','westbound'): raise ValueError('Direction must be eastbound or westbound')
    generated=(pair_id or str(x.get('pair_id','')).strip().upper() or 'PAIR-{}'.format(int(time.time()*1000)))
    if not re.fullmatch(r'[A-Z0-9_-]{1,30}',generated): raise ValueError('Pair ID is invalid')
    active=1 if x.get('active_status',True) else 0
    cameras={}
    for role,key in (('wide_angle','main_camera'),('plate','plate_camera')):
        if role == 'plate' and x.get(key) is None:
            if 'plate' in (old_by_role or {}):
                raise ValueError('Include the existing plate camera when editing this pair')
            continue
        item=x.get(key) or {}
        old=(old_by_role or {}).get(role)
        name=str(item.get('camera_name','')).strip()
        path=str(item.get('rtsp_path','')).strip().lstrip('/')
        if not name or not path: raise ValueError('{} camera name and RTSP path are required'.format('Main' if role == 'wide_angle' else 'Plate'))
        if not re.fullmatch(r'[A-Za-z0-9_./-]+',path): raise ValueError('RTSP path contains unsupported characters')
        port=int(item.get('rtsp_port',8554))
        if not 1<=port<=65535: raise ValueError('RTSP port is invalid')
        stream=item.get('stream_type','main')
        if stream not in ('main','sub'): raise ValueError('Stream type is invalid')
        password=item.get('password','')
        username=str(item.get('username','')).strip() or (old or {}).get('username','')
        cameras[role]=dict(camera_name=name,location=location,ip_address=validate_private_ip(str(item.get('ip_address','')).strip()),rtsp_port=port,rtsp_path=path,username=username,stream_type=stream,camera_type=role,direction=direction,pair_id=generated,pair_name=pair_name,active_status=active,password_encrypted=encrypt_password(password) if password else (old or {}).get('password_encrypted'))
    return generated,pair_name,cameras

def _serialize_pair(rows):
    by_role={row['camera_type']:row for row in rows}
    first=rows[0]
    return {'pair_id':first['pair_id'],'pair_name':first.get('pair_name') or first.get('direction','').title(),'location':first['location'],'direction':first.get('direction'),'active_status':all(bool(row.get('active_status')) for row in rows),'complete':set(by_role)=={'wide_angle','plate'},'main_camera':_public(by_role['wide_angle']) if by_role.get('wide_angle') else None,'plate_camera':_public(by_role['plate']) if by_role.get('plate') else None}

@cameras_bp.route('/pairs',methods=['GET'])
def list_pairs():
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    rows=execute_query("SELECT * FROM cameras WHERE pair_id IS NOT NULL AND pair_id<>'' ORDER BY pair_id,camera_type",fetch_mode='all')
    groups={}
    for row in rows:
        if ip_camera_manager and row.get('ip_address'): row.update(ip_camera_manager.status(row['camera_id']))
        groups.setdefault(row['pair_id'],[]).append(row)
    return jsonify(success=True,data=[_serialize_pair(group) for group in groups.values()])

def _insert_camera(db, role, camera):
    camera_id = 'CAM-IP-{}-{}'.format(time.time_ns(), 'MAIN' if role == 'wide_angle' else 'PLATE')
    db.execute(text("""INSERT INTO cameras (camera_id,camera_name,camera_type,direction,pair_id,pair_name,location,ip_address,rtsp_port,rtsp_path,username,password_encrypted,stream_type,status,active_status,stream_url,installed_date) VALUES (:id,:camera_name,:camera_type,:direction,:pair_id,:pair_name,:location,:ip_address,:rtsp_port,:rtsp_path,:username,:password_encrypted,:stream_type,IF(:active_status=1,'active','inactive'),:active_status,'managed_rtsp',:installed)"""),dict(camera,id=camera_id,installed=date.today()))

@cameras_bp.route('/pairs',methods=['POST'])
def create_pair():
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    try:
        pair_id,pair_name,cameras=_pair_payload()
        if _pair(pair_id): raise ValueError('Pair ID already exists')
        with get_db_session() as db:
            for role, camera in cameras.items():
                _insert_camera(db, role, camera)
        rows=_pair(pair_id)
        if ip_camera_manager and cameras['wide_angle']['active_status']:
            for row in rows: ip_camera_manager.start(row)
        return jsonify(success=True,data=_serialize_pair(rows)),201
    except (ValueError,RuntimeError) as e: return jsonify(success=False,error=str(e)),400
    except Exception:
        logger.exception('Camera pair registration failed'); return jsonify(success=False,error='Unable to save camera pair. Check the server log.'),500

@cameras_bp.route('/pairs/<pair_id>',methods=['PUT'])
def update_pair(pair_id):
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    rows=_pair(pair_id)
    if not rows: return jsonify(success=False,error='Camera pair not found'),404
    if not any(row['camera_type'] == 'wide_angle' for row in rows):
        return jsonify(success=False, error='Missing main camera'), 409
    try:
        old={row['camera_type']:row for row in rows}
        _,pair_name,cameras=_pair_payload(old,pair_id)
        with get_db_session() as db:
            for role,camera in cameras.items():
                if role not in old:
                    _insert_camera(db, role, camera)
                    continue
                db.execute(text("""UPDATE cameras SET camera_name=:camera_name,direction=:direction,pair_name=:pair_name,location=:location,ip_address=:ip_address,rtsp_port=:rtsp_port,rtsp_path=:rtsp_path,username=:username,password_encrypted=:password_encrypted,stream_type=:stream_type,active_status=:active_status,status=IF(:active_status=1,'active','inactive') WHERE camera_id=:id"""),dict(camera,id=old[role]['camera_id']))
        updated=_pair(pair_id)
        if ip_camera_manager:
            for row in updated:
                ip_camera_manager.stop(row['camera_id'])
                if row['active_status']: ip_camera_manager.start(row)
        return jsonify(success=True,data=_serialize_pair(updated))
    except (ValueError,RuntimeError) as e: return jsonify(success=False,error=str(e)),400
    except Exception:
        logger.exception('Camera pair update failed'); return jsonify(success=False,error='Unable to update camera pair. Check the server log.'),500

@cameras_bp.route('/pairs/<pair_id>/active',methods=['PATCH'])
def set_pair_active(pair_id):
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    rows=_pair(pair_id)
    if not rows: return jsonify(success=False,error='Camera pair not found'),404
    active=1 if (request.get_json(silent=True) or {}).get('active_status') else 0
    execute_query("UPDATE cameras SET active_status=:active,status=IF(:active=1,'active','inactive') WHERE pair_id=:pair_id",{'active':active,'pair_id':pair_id},'none')
    if ip_camera_manager:
        for row in _pair(pair_id):
            ip_camera_manager.stop(row['camera_id'])
            if active: ip_camera_manager.start(row)
    return jsonify(success=True,message='Camera pair {}'.format('activated' if active else 'deactivated'))

@cameras_bp.route('/pairs/<pair_id>',methods=['DELETE'])
def delete_pair(pair_id):
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    rows=_pair(pair_id)
    if not rows: return jsonify(success=False,error='Camera pair not found'),404
    # Violations intentionally have no cascading foreign key to camera registrations.
    with get_db_session() as db:
        db.execute(text('DELETE FROM cameras WHERE pair_id=:pair_id'),{'pair_id':pair_id})
    if ip_camera_manager:
        for row in rows: ip_camera_manager.stop(row['camera_id'])
    return jsonify(success=True,message='Camera pair deleted; historical violations and evidence were preserved')

@cameras_bp.route('',methods=['GET'])
def list_cameras():
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    cams=execute_query('SELECT * FROM cameras ORDER BY camera_id',fetch_mode='all')
    for c in cams:
        if ip_camera_manager and c.get('ip_address'): c.update(ip_camera_manager.status(c['camera_id']))
    return jsonify(success=True,data=[_public(c) for c in cams])

@cameras_bp.route('',methods=['POST'])
def create_camera():
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    try:
        d=_payload(); _validate_pair(d); cid='CAM-IP-{:010d}'.format(int(time.time()*1000))
        execute_query("""INSERT INTO cameras (camera_id,camera_name,camera_type,direction,pair_id,location,ip_address,rtsp_port,rtsp_path,username,password_encrypted,stream_type,status,active_status,stream_url,installed_date) VALUES (:id,:name,:role,:direction,:pair_id,:location,:ip,:port,:path,:username,:password,:stream,'active',:active,'managed_rtsp',:installed)""",dict(id=cid,name=d['camera_name'],role=d['camera_type'],direction=d['direction'],pair_id=d['pair_id'],location=d['location'],ip=d['ip_address'],port=d['rtsp_port'],path=d['rtsp_path'],username=d['username'],password=d['password_encrypted'],stream=d['stream_type'],active=d['active_status'],installed=date.today()),'none')
        c=_camera(cid)
        if d['active_status'] and ip_camera_manager: ip_camera_manager.start(c)
        return jsonify(success=True,data=_public(c)),201
    except (ValueError, RuntimeError) as e:
        logger.warning('Camera registration rejected: %s', e)
        return jsonify(success=False,error=str(e)),400
    except Exception:
        logger.exception('Camera registration failed')
        return jsonify(success=False,error='Unable to save camera. Check the server log.'),500

@cameras_bp.route('/<camera_id>',methods=['PUT'])
def update_camera(camera_id):
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    old=_camera(camera_id)
    if not old: return jsonify(success=False,error='Camera not found'),404
    try:
        d=_payload(old); _validate_pair(d, camera_id)
        execute_query('''UPDATE cameras SET camera_name=:name,camera_type=:role,direction=:direction,pair_id=:pair_id,location=:location,ip_address=:ip,rtsp_port=:port,rtsp_path=:path,username=:username,password_encrypted=:password,stream_type=:stream,active_status=:active WHERE camera_id=:id''',dict(id=camera_id,name=d['camera_name'],role=d['camera_type'],direction=d['direction'],pair_id=d['pair_id'],location=d['location'],ip=d['ip_address'],port=d['rtsp_port'],path=d['rtsp_path'],username=d['username'],password=d['password_encrypted'],stream=d['stream_type'],active=d['active_status']),'none')
        if ip_camera_manager:
            ip_camera_manager.stop(camera_id)
            if d['active_status']: ip_camera_manager.start(_camera(camera_id))
        return jsonify(success=True,data=_public(_camera(camera_id)))
    except (ValueError, RuntimeError) as e:
        logger.warning('Camera update rejected for %s: %s', camera_id, e)
        return jsonify(success=False,error=str(e)),400
    except Exception:
        logger.exception('Camera update failed for %s', camera_id)
        return jsonify(success=False,error='Unable to save camera. Check the server log.'),500

@cameras_bp.route('/<camera_id>',methods=['DELETE'])
def deactivate_camera(camera_id):
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    execute_query("UPDATE cameras SET active_status=0,status='inactive' WHERE camera_id=:id",{'id':camera_id},'none')
    if ip_camera_manager: ip_camera_manager.stop(camera_id)
    return jsonify(success=True,message='Camera deactivated')

@cameras_bp.route('/<camera_id>/permanent',methods=['DELETE'])
def delete_camera(camera_id):
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    if not _camera(camera_id): return jsonify(success=False,error='Camera not found'),404
    execute_query('DELETE FROM cameras WHERE camera_id=:id',{'id':camera_id},'none')
    if ip_camera_manager: ip_camera_manager.stop(camera_id)
    return jsonify(success=True,message='Camera deleted permanently')

@cameras_bp.route('/<camera_id>/reconnect',methods=['POST'])
def reconnect(camera_id):
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    if not ip_camera_manager: return jsonify(success=False,error='Camera manager is not initialized'),503
    c=_camera(camera_id)
    if not c or not c.get('ip_address'): return jsonify(success=False,error='Managed camera not found'),404
    # Manual Test/Reconnect must replace even a live retry thread.
    ip_camera_manager.start(c, force=True)
    return jsonify(success=True,message='Reconnect started')

@cameras_bp.route('/<camera_id>/test', methods=['POST'])
def test_camera(camera_id):
    """Start the managed worker; clients poll GET for the async result."""
    # RTSP negotiation intentionally stays out of the request thread.
    return reconnect(camera_id)

def _mjpeg(camera_id):
    last_sequence = -1
    # Full-resolution JPEG encoding for multiple cameras can starve capture and
    # AI threads.  The dashboard renders a much smaller image, so encode a
    # right-sized preview at a stable rate.
    preview_fps = max(1, min(30, PERFORMANCE_CONFIG.get('preview_fps', 20)))
    frame_interval = 1 / preview_fps
    next_frame_at = time.monotonic()
    while True:
        # Pace against a fixed deadline. Sleeping for a full interval after
        # resize/JPEG encoding makes the real FPS equal to processing time
        # plus the interval (for example, 12 configured FPS becomes ~8 FPS).
        remaining = next_frame_at - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        now = time.monotonic()
        next_frame_at = max(next_frame_at + frame_interval, now)
        frame,sequence=(ip_camera_manager.preview_frame(camera_id)
                        if ip_camera_manager else (None,0))
        if frame is not None and sequence != last_sequence:
            height,width=frame.shape[:2]
            if width > 640:
                preview_height=max(1,round(height*(640/width)))
                frame=cv2.resize(frame,(640,preview_height),interpolation=cv2.INTER_AREA)
            ok,jpg=cv2.imencode('.jpg',frame,[cv2.IMWRITE_JPEG_QUALITY,60])
            if ok:
                last_sequence=sequence
                yield b'--frame\r\nContent-Type: image/jpeg\r\nCache-Control: no-store\r\n\r\n'+jpg.tobytes()+b'\r\n'
@cameras_bp.route('/<camera_id>/preview')
def preview(camera_id):
    if not _admin(): return jsonify(success=False,error='Not authenticated'),401
    if not _camera(camera_id): return jsonify(success=False,error='Camera not found'),404
    response=Response(_mjpeg(camera_id),mimetype='multipart/x-mixed-replace; boundary=frame')
    response.headers['Cache-Control']='no-store, no-cache, must-revalidate, max-age=0'
    response.headers['X-Accel-Buffering']='no'
    return response

@cameras_bp.route('/feed/<camera_type>')
def legacy_feed(camera_type):
    if camera_type not in ('wide_angle','plate') or not video_capture_manager: return jsonify(success=False,error='Unavailable'),404
    def frames():
        while True:
            f=video_capture_manager.get_frame(camera_type)
            if f is not None:
                ok,j=cv2.imencode('.jpg',f)
                if ok: yield b'--frame\r\nContent-Type: image/jpeg\r\n\r\n'+j.tobytes()+b'\r\n'
            time.sleep(.05)
    return Response(frames(),mimetype='multipart/x-mixed-replace; boundary=frame')
