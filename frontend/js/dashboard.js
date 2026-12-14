// iCapture Multi-Page Dashboard JavaScript

const API_BASE = '/api';
let currentPage = 1;
const itemsPerPage = 10;
let currentFilters = {
    status: '',
    search: '',
    dateRange: '',
    location: ''
};
let lastViolationsData = null;
let lastAlertsData = null;
let latestViolationId = null;
let unseenViolationCount = 0;
let alertsRequestInFlight = false;
let markFetchedViolationsAsViewed = false;
const VIOLATIONS_VIEWED_STORAGE_KEY = 'icapture.lastViewedViolationId';
let lastViewedViolationId = getStoredLastViewedViolationId();
let notificationsEnabled = true;

// ========== NOTIFICATION SYSTEM ==========
function playAlertSound() {
    // Create beep using Web Audio API
    const audioContext = new (window.AudioContext || window.webkitAudioContext)();
    const oscillator = audioContext.createOscillator();
    const gainNode = audioContext.createGain();

    oscillator.connect(gainNode);
    gainNode.connect(audioContext.destination);

    oscillator.frequency.value = 800; // Hz
    oscillator.type = 'sine';
    gainNode.gain.value = 0.3;

    oscillator.start();
    setTimeout(() => {
        oscillator.stop();
        audioContext.close();
    }, 200);
}

function showViolationNotification(count = 1) {
    // Visual toast notification
    showToast(`🚨 New Violation Detected!`, 'alert');

    // Play sound
    if (notificationsEnabled) {
        playAlertSound();
    }

    // Browser notification (if permitted)
    if ('Notification' in window && Notification.permission === 'granted') {
        new Notification('iCapture Alert', {
            body: `${count} new helmet violation detected!`,
            icon: '/favicon.ico',
            tag: 'violation-alert'
        });
    }

    // Flash the header
    const header = document.querySelector('.page-header');
    if (header) {
        header.classList.add('flash-alert');
        setTimeout(() => header.classList.remove('flash-alert'), 2000);
    }
}

function updateViolationNavBadge(count) {
    const badge = document.getElementById('violationsNavBadge');
    if (!badge) return;
    unseenViolationCount = Math.max(0, count);
    badge.textContent = unseenViolationCount > 99 ? '99+' : String(unseenViolationCount);
    badge.hidden = unseenViolationCount === 0;
}

function getStoredLastViewedViolationId() {
    try {
        const value = Number.parseInt(localStorage.getItem(VIOLATIONS_VIEWED_STORAGE_KEY), 10);
        return Number.isFinite(value) && value > 0 ? value : 0;
    } catch (error) {
        return 0;
    }
}

function markViolationsViewed(viewedThroughId = latestViolationId) {
    updateViolationNavBadge(0);
    if (!Number.isFinite(viewedThroughId)) {
        // Handles a click made before the initial alerts request finishes.
        markFetchedViolationsAsViewed = true;
        return;
    }
    lastViewedViolationId = Math.max(lastViewedViolationId, viewedThroughId);
    try {
        localStorage.setItem(
            VIOLATIONS_VIEWED_STORAGE_KEY, String(lastViewedViolationId));
    } catch (error) {
        // The current page session still behaves correctly if storage is blocked.
    }
}

// Request notification permission on load
function requestNotificationPermission() {
    if ('Notification' in window && Notification.permission === 'default') {
        Notification.requestPermission();
    }
}

// ========== PAGE NAVIGATION ==========
function initPageNavigation() {
    const navLinks = document.querySelectorAll('.nav-link');
    const pages = document.querySelectorAll('.page-content');
    const pageTitle = document.querySelector('.page-title');

    navLinks.forEach(link => {
        link.addEventListener('click', (e) => {
            e.preventDefault();
            const targetPage = link.getAttribute('data-page');

            if (targetPage === 'violations') {
                markViolationsViewed();
            }

            // Update active link
            navLinks.forEach(l => l.classList.remove('active'));
            link.classList.add('active');

            // Show target page
            pages.forEach(p => p.classList.remove('active'));
            const page = document.getElementById(`${targetPage}-page`);
            if (page) {
                page.classList.add('active');

                // Update page title
                const pageNames = {
                    'dashboard': 'Dashboard',
                    'cameras': 'Cameras',
                    'violations': 'Violations',
                    'reports': 'Reports & Analytics',
                    'storage': 'Evidence Storage Management',
                    'settings': 'Settings'
                };
                pageTitle.textContent = pageNames[targetPage] || 'Dashboard';

                // Load page-specific data
                if (targetPage === 'dashboard') {
                    fetchAlerts();
                    loadDashboardCameras();
                } else if (targetPage === 'violations') {
                    fetchViolations();
                } else if (targetPage === 'reports') {
                    fetchReportsData();
                } else if (targetPage === 'cameras') {
                    loadCameras();
                } else if (targetPage === 'storage' && window.loadStoragePageData) {
                    window.loadStoragePageData();
                }
            }
        });
    });
}

// ========== DATE/TIME ==========
function updateDateTime() {
    const now = new Date();
    const options = {
        year: 'numeric',
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit'
    };
    const dateTimeEl = document.getElementById('currentDateTime');
    if (dateTimeEl) {
        dateTimeEl.textContent = now.toLocaleDateString('en-US', options);
    }
}

function enableNotifications() {
    requestNotificationPermission();
    const bell = document.getElementById('notificationBell');
    if (bell) {
        bell.classList.add('is-active');
        bell.setAttribute('aria-label', 'Notifications enabled');
        bell.title = 'Notifications enabled';
    }
    showToast('Notifications enabled');
}

// ========== DASHBOARD - ALERTS TABLE ==========
async function fetchAlerts() {
    if (alertsRequestInFlight) return;
    alertsRequestInFlight = true;
    try {
        const response = await fetch(`${API_BASE}/violations?limit=5&status=pending`);
        const result = await response.json();

        if (result.success) {
            const ids = result.data
                .map(violation => Number(violation.id))
                .filter(Number.isFinite);
            const newestId = ids.length ? Math.max(...ids) : 0;
            const dataString = JSON.stringify(result.data);
            const violationsPageActive = document.getElementById(
                'violations-page')?.classList.contains('active');

            if (markFetchedViolationsAsViewed || violationsPageActive) {
                markFetchedViolationsAsViewed = false;
                markViolationsViewed(newestId);
            }

            // A newest-ID comparison still works when this five-row list is full.
            if (latestViolationId !== null && newestId > latestViolationId) {
                const newCount = ids.filter(
                    id => id > Math.max(latestViolationId, lastViewedViolationId)
                ).length;
                if (!violationsPageActive && newCount > 0) {
                    updateViolationNavBadge(unseenViolationCount + newCount);
                    showViolationNotification(newCount);
                }
                if (violationsPageActive) {
                    currentPage = 1;
                    await fetchViolations();
                }
            } else if (latestViolationId === null) {
                // Restore only records created after the last viewed violation.
                updateViolationNavBadge(ids.filter(
                    id => id > lastViewedViolationId).length);
            }
            latestViolationId = Math.max(latestViolationId || 0, newestId);

            if (dataString !== lastAlertsData) {
                lastAlertsData = dataString;
                displayAlerts(result.data);
            }
        }
    } catch (error) {
        console.error('Error fetching alerts:', error);
    } finally {
        alertsRequestInFlight = false;
    }
}

function displayAlerts(alerts) {
    const tbody = document.getElementById('alertsTableBody');
    if (!tbody) return;

    if (alerts.length === 0) {
        tbody.innerHTML = '<tr><td colspan="4" class="no-data">No active alerts</td></tr>';
        return;
    }

    tbody.innerHTML = alerts.map(alert => `
        <tr>
            <td>${formatDateTime(alert.violation_datetime)}</td>
            <td><strong>${alert.plate_number || 'Manual verification required'}</strong></td>
            <td><span class="badge badge-no-helmet">No Helmet</span></td>
            <td>${alert.camera_id}</td>
        </tr>
    `).join('');
}

// ========== VIOLATIONS PAGE ==========
async function fetchViolations() {
    try {
        const params = new URLSearchParams({
            limit: itemsPerPage,
            offset: (currentPage - 1) * itemsPerPage
        });

        if (currentFilters.status) params.append('status', currentFilters.status);
        if (currentFilters.search) params.append('plate_number', currentFilters.search);
        if (currentFilters.location) params.append('location', currentFilters.location);

        const response = await fetch(`${API_BASE}/violations?${params}`);
        const result = await response.json();

        if (result.success) {
            const dataString = JSON.stringify(result.data);
            if (dataString !== lastViolationsData) {
                lastViolationsData = dataString;
                displayViolationsGrid(result.data);
            }
            updatePageInfo(result.count);
        }
    } catch (error) {
        console.error('Error fetching violations:', error);
    }
}

function displayViolationsGrid(violations) {
    const grid = document.getElementById('violationsGrid');
    if (!grid) return;

    if (violations.length === 0) {
        grid.innerHTML = '<div class="no-data" style="grid-column: 1/-1; padding: 3rem; text-align: center;">No violations found</div>';
        return;
    }

    grid.innerHTML = violations.map(v => `
        <div class="violation-card">
            <div class="violation-thumbnail">
                ${v.rider_image_path
            ? `<img src="${getEvidenceImageUrl(v.id, 'rider')}" alt="Rider" class="thumbnail-img">`
            : '<div class="thumbnail-placeholder">📷</div>'
        }
            </div>
            
            <div class="violation-info">
                <div class="violation-time">${formatDateTime(v.violation_datetime)}</div>
                <div class="violation-location">${v.camera_location}</div>
            </div>
            
            <div class="violation-plate">
                ${v.plate_number || '<span style="color: var(--warning)">Manual verification required</span>'}
            </div>
            
            <span class="badge badge-${v.status}">${v.status.toUpperCase()}</span>
            
            <button class="btn-view" onclick="viewViolation(${v.id})">View Details</button>
        </div>
    `).join('');
}

// ========== VIEW VIOLATION MODAL ==========
async function viewViolation(id) {
    try {
        const response = await fetch(`${API_BASE}/violations/${id}`);
        const result = await response.json();

        if (result.success) {
            // Also fetch LTO data if plate number exists
            let ltoData = null;
            let ltoLookupError = false;
            if (result.data.plate_number) {
                try {
                    const ltoResponse = await fetch(`${API_BASE}/lto/lookup/${result.data.plate_number}`);
                    const ltoResult = await ltoResponse.json();
                    if (ltoResult.success && ltoResult.found) {
                        ltoData = ltoResult.data;
                    } else if (!ltoResponse.ok || !ltoResult.success) {
                        ltoLookupError = true;
                    }
                } catch (ltoError) {
                    console.log('LTO lookup unavailable:', ltoError);
                    ltoLookupError = true;
                }
            }

            showViolationModal(result.data, ltoData, ltoLookupError);
        }
    } catch (error) {
        console.error('Error fetching violation:', error);
        showToast('Failed to load violation details');
    }
}

function getEvidenceImageUrl(violationId, imageType) {
    return `${API_BASE}/evidence/${encodeURIComponent(violationId)}/${encodeURIComponent(imageType)}`;
}

function getCameraPreviewUrl(cameraId, reconnect = false) {
    const base = `${API_BASE}/cameras/${encodeURIComponent(cameraId)}/preview`;
    return reconnect ? `${base}?reconnect=${Date.now()}` : base;
}

function assignDashboardCameraStream(stream, camera, forceReconnect = false) {
    const cameraChanged = stream.dataset.cameraId !== camera.camera_id;
    const cameOnline = stream.dataset.online !== 'true' && Boolean(camera.online);
    const shouldReconnect = forceReconnect || cameOnline || stream.dataset.failed === 'true';

    if (stream.dataset.retryHandlerInstalled !== 'true') {
        stream.dataset.retryHandlerInstalled = 'true';
        stream.addEventListener('load', () => {
            delete stream.dataset.failed;
            stream.classList.remove('camera-stream-error');
        });
        stream.addEventListener('error', () => {
            stream.dataset.failed = 'true';
            stream.classList.add('camera-stream-error');
            const failedCameraId = stream.dataset.cameraId;
            window.setTimeout(() => {
                if (stream.dataset.cameraId === failedCameraId && stream.isConnected) {
                    stream.src = getCameraPreviewUrl(failedCameraId, true);
                }
            }, 2000);
        });
    }

    if (cameraChanged || shouldReconnect || !stream.getAttribute('src')) {
        stream.dataset.cameraId = camera.camera_id;
        delete stream.dataset.failed;
        stream.src = getCameraPreviewUrl(camera.camera_id, !cameraChanged || forceReconnect);
    }
    stream.dataset.online = camera.online ? 'true' : 'false';
}

async function loadDetectionState() {
    const element = document.getElementById('detectionState');
    if (!element) return;
    try {
        const response = await fetch(API_BASE + '/health', {cache: 'no-store'});
        const {detection} = await response.json();
        const reasons = Object.entries(detection.feeds).map(([id, feed]) =>
            id + ' · ' + (feed.fresh ? feed.fps + ' FPS · ' + feed.reason : 'No recent frames'));
        element.dataset.ready = String(detection.ready);
        element.textContent = [detection.message, ...reasons].join('   /   ');
    } catch {
        element.dataset.ready = 'false';
        element.textContent = 'Unable to check detection status';
    }
}

async function loadDashboardCameras() {
    loadDetectionState();
    const container = document.getElementById('dashboardCameraPairs');
    if (!container) return;
    try {
        const response = await fetch(`${API_BASE}/cameras/pairs`);
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error(result.error || 'Unable to load cameras');
        const pairs=(result.data || []).filter(pair => pair.main_camera && Boolean(Number(pair.main_camera.active_status)));
        const signature=JSON.stringify(pairs.map(p => [p.pair_id,p.main_camera?.online,p.plate_camera?.online,p.main_camera?.camera_name,p.plate_camera?.camera_name]));
        if (container.dataset.signature === signature) return;
        container.dataset.signature=signature;
        container.innerHTML=pairs.length ? pairs.map(pair => `<section class="dashboard-camera-pair"><h3>${escapeHtml(pair.pair_name)} <small>${escapeHtml(pair.direction || '')} · ${escapeHtml(pair.location)}</small></h3><div class="camera-feeds-grid">${dashboardCameraCard(pair.main_camera,'MAIN / HELMET')}${dashboardCameraCard(pair.plate_camera,'PLATE / OCR')}</div></section>`).join('') : '<p class="no-data">Register an active main camera in Cameras to begin helmet checks.</p>';
        observeDashboardStreams(container);
    } catch (error) {
        console.error('Could not load dashboard cameras:', error);
        container.innerHTML='<p class="camera-error">Camera pairs could not be loaded.</p>';
    }
}

function dashboardCameraCard(camera, role) {
    if (!camera) return '';
    const online=Boolean(camera?.online);
    return `<article class="camera-card"><div class="camera-card-header"><div><span class="camera-role">${role}</span><h3>${escapeHtml(camera.camera_name)}</h3></div><span class="live-badge ${online ? 'online' : ''}"><span class="live-dot" aria-hidden="true"></span>${online ? 'ONLINE' : 'OFFLINE'}</span></div><div class="camera-viewport">${online ? `<img alt="Live preview for ${escapeHtml(camera.camera_name)}" class="camera-stream" data-lazy-preview="${API_BASE}/cameras/${encodeURIComponent(camera.camera_id)}/preview">` : ''}<div class="camera-offline" ${online ? 'hidden' : ''}>Camera Offline</div></div></article>`;
}

function observeDashboardStreams(container) {
    const images=[...container.querySelectorAll('[data-lazy-preview]')];
    if (!('IntersectionObserver' in window)) { images.forEach(img => { img.src=img.dataset.lazyPreview; }); return; }
    const observer=new IntersectionObserver(entries => entries.forEach(entry => {
        const img=entry.target;
        if (entry.isIntersecting) { if (!img.src) img.src=img.dataset.lazyPreview; }
        else img.removeAttribute('src');
    }),{rootMargin:'200px'});
    images.forEach(img => { img.addEventListener('error',()=>{ img.hidden=true; img.nextElementSibling.hidden=false; }); observer.observe(img); });
}

// ========== MANAGED IP CAMERAS ==========
const phoneRtspPaths = { main: 'live', sub: 'live' };

function escapeHtml(value) {
    const node = document.createElement('div');
    node.textContent = value == null ? '' : String(value);
    return node.innerHTML;
}

function resetCameraForm(pair = null) {
    const form = document.getElementById('cameraForm');
    if (!form) return;
    form.reset();
    document.getElementById('cameraPairId').value=pair?.pair_id || '';
    document.getElementById('cameraPairIdDisplay').value=pair?.pair_id || 'Generated automatically';
    document.getElementById('cameraPairName').value=pair?.pair_name || '';
    document.getElementById('cameraLocation').value=pair?.location || '';
    document.getElementById('cameraDirection').value=pair?.direction || 'eastbound';
    document.getElementById('cameraActive').checked=pair ? Boolean(pair.active_status) : true;
    for (const [prefix,camera] of [['main',pair?.main_camera],['plate',pair?.plate_camera]]) {
        document.getElementById(`${prefix}CameraName`).value=camera?.camera_name || '';
        document.getElementById(`${prefix}CameraIp`).value=camera?.ip_address || '';
        document.getElementById(`${prefix}CameraPort`).value=camera?.rtsp_port || 8554;
        document.getElementById(`${prefix}CameraPath`).value=camera?.rtsp_path || 'live';
        document.getElementById(`${prefix}CameraUsername`).value='';
        document.getElementById(`${prefix}CameraPassword`).value='';
        document.getElementById(`${prefix}CameraStream`).value=camera?.stream_type || 'main';
    }
    const plate = document.getElementById('usePlateCamera');
    plate.checked = Boolean(pair?.plate_camera);
    plate.disabled = Boolean(pair?.plate_camera);
    plate.dispatchEvent(new Event('change'));
    form.hidden = false;
}

async function loadCameras() {
    const list = document.getElementById('cameraList');
    if (!list) return;
    try {
        const response = await fetch(`${API_BASE}/cameras/pairs`);
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error(result.error || 'Could not load cameras');
        const pairs=result.data || [];
        list.innerHTML=pairs.length ? pairs.map(pair => `<article class="managed-pair-card"><header><div><h3>${escapeHtml(pair.pair_name)}</h3><p>${escapeHtml(pair.pair_id)} · ${escapeHtml(pair.direction)} · ${escapeHtml(pair.location)}</p></div><span class="pair-state ${pair.active_status ? 'online' : 'offline'}">${pair.active_status ? 'Active' : 'Inactive'}</span></header><div class="managed-pair-cameras">${managedPairCamera(pair.main_camera,'Main Camera','Helmet Detection')}${managedPairCamera(pair.plate_camera,'Plate Camera','Plate Number Recognition')}</div><div class="camera-actions"><button class="btn btn-secondary" data-camera-action="test" data-camera-id="${escapeHtml(pair.main_camera?.camera_id)}">Test Main</button>${pair.plate_camera ? `<button class="btn btn-secondary" data-camera-action="test" data-camera-id="${escapeHtml(pair.plate_camera.camera_id)}">Test Plate</button>` : ''}<button class="btn btn-secondary" data-camera-action="edit" data-pair-id="${escapeHtml(pair.pair_id)}">Edit Pair</button><button class="btn btn-secondary" data-camera-action="toggle" data-pair-id="${escapeHtml(pair.pair_id)}" data-active="${pair.active_status ? '0' : '1'}">${pair.active_status ? 'Deactivate' : 'Activate'}</button><button class="btn btn-danger" data-camera-action="delete" data-pair-id="${escapeHtml(pair.pair_id)}">Delete Pair</button></div></article>`).join('') : '<p class="no-data">No camera pairs have been registered.</p>';
        list._pairs=pairs;
    } catch (error) { list.innerHTML = `<p class="camera-error">${escapeHtml(error.message)}</p>`; }
}

function managedPairCamera(camera,title,role) {
    if (!camera) return `<div class="managed-pair-camera missing"><h4>${title}</h4><p>Optional camera not configured</p></div>`;
    return `<div class="managed-pair-camera"><div><h4>${title}: ${escapeHtml(camera.camera_name)}</h4><p>${role}</p><small>${escapeHtml(camera.ip_address)}:${escapeHtml(camera.rtsp_port)} · ${escapeHtml(camera.stream_type)}</small></div><span class="camera-state ${camera.online ? 'online' : 'offline'}">${camera.online ? 'Online' : 'Offline'}</span></div>`;
}

function initCameraManagement() {
    const form = document.getElementById('cameraForm');
    if (!form) return;
    const plate = document.getElementById('usePlateCamera');
    plate.addEventListener('change', () => {
        const fields = document.getElementById('plateCameraFields');
        fields.hidden = fields.disabled = !plate.checked;
    });
    document.getElementById('showCameraForm').addEventListener('click', () => resetCameraForm());
    document.getElementById('cancelCameraForm').addEventListener('click', () => { form.hidden = true; });
    form.querySelectorAll('[data-test-form-camera]').forEach(button => button.addEventListener('click', async () => {
        const pair=(document.getElementById('cameraList')._pairs || []).find(p => p.pair_id===document.getElementById('cameraPairId').value);
        const camera=button.dataset.testFormCamera==='main' ? pair?.main_camera : pair?.plate_camera;
        if (!camera) { showToast('Save the camera pair before testing its connection.','info'); return; }
        const response=await fetch(`${API_BASE}/cameras/${encodeURIComponent(camera.camera_id)}/test`,{method:'POST'});
        const result=await response.json();
        showToast(result.message || result.error,result.success?'success':'error');
    }));
    form.addEventListener('submit', async event => {
        event.preventDefault(); const id=document.getElementById('cameraPairId').value;
        const cameraPayload=prefix => ({camera_name:document.getElementById(`${prefix}CameraName`).value,ip_address:document.getElementById(`${prefix}CameraIp`).value,rtsp_port:Number(document.getElementById(`${prefix}CameraPort`).value),rtsp_path:document.getElementById(`${prefix}CameraPath`).value,username:document.getElementById(`${prefix}CameraUsername`).value,password:document.getElementById(`${prefix}CameraPassword`).value,stream_type:document.getElementById(`${prefix}CameraStream`).value});
        const payload={pair_name:document.getElementById('cameraPairName').value,location:document.getElementById('cameraLocation').value,direction:document.getElementById('cameraDirection').value,active_status:document.getElementById('cameraActive').checked,main_camera:cameraPayload('main'),plate_camera:plate.checked ? cameraPayload('plate') : null};
        const response=await fetch(`${API_BASE}/cameras/pairs${id ? `/${encodeURIComponent(id)}` : ''}`,{method:id?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
        let result;
        try { result = await response.json(); }
        catch (_) { showToast(`Camera API returned HTTP ${response.status}. Check the server terminal.`, 'error'); return; }
        if (!response.ok || !result.success) { showToast(result.error || 'Could not save camera', 'error'); return; }
        form.hidden=true; showToast('Camera pair saved. Connections are being checked.','success'); loadCameras(); loadDashboardCameras();
    });
    document.getElementById('cameraList').addEventListener('click', async event => {
        const button = event.target.closest('[data-camera-action]'); if (!button) return;
        const id=button.dataset.cameraId,pairId=button.dataset.pairId,action=button.dataset.cameraAction;
        if(action==='edit') return resetCameraForm((document.getElementById('cameraList')._pairs || []).find(p => p.pair_id===pairId));
        if(action==='delete' && !confirm('Delete both camera registrations? Historical violations and evidence will be preserved.')) return;
        if(action==='toggle' && !confirm(`${button.dataset.active==='1'?'Activate':'Deactivate'} this camera pair?`)) return;
        let endpoint=`${API_BASE}/cameras/${encodeURIComponent(id)}/test`,options={method:'POST'};
        if(action==='delete'){endpoint=`${API_BASE}/cameras/pairs/${encodeURIComponent(pairId)}`;options={method:'DELETE'};}
        if(action==='toggle'){endpoint=`${API_BASE}/cameras/pairs/${encodeURIComponent(pairId)}/active`;options={method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({active_status:button.dataset.active==='1'})};}
        const response=await fetch(endpoint,options); const result=await response.json();
        showToast(result.message || (result.success?'Camera pair updated':result.error),result.success?'success':'error'); loadCameras(); loadDashboardCameras();
    });
}

// ========== CLOSE MODAL ==========
function closeModal() {
    const modal = document.getElementById('violationModal');
    if (modal) {
        modal.classList.remove('active');
    }
}

function showViolationModal(violation, ltoData = null, ltoLookupError = false) {
    const modal = document.getElementById('violationModal');
    const modalBody = document.getElementById('modalBody');

    const evStatus = violation.evidence_status || 'active';
    const isPreserved = Boolean(violation.is_preserved);
    const isUnderReview = Boolean(violation.is_under_review);

    const riderSrc = getEvidenceImageUrl(violation.id, 'rider');
    const plateSrc = getEvidenceImageUrl(violation.id, 'plate');

    modalBody.innerHTML = `
        <div class="modal-layout">
            <div class="modal-left">
                <h3 class="modal-section-title">Rider Identification</h3>
                <div class="evidence-image-large">
                    ${evStatus === 'expired' 
                        ? '<div class="modal-img-placeholder expired"><span style="font-size: 2.5rem">⏳</span><p>Evidence Image Expired & Safely Removed</p><small style="color: var(--text-muted)">Record retained for legal/reporting integrity</small></div>'
                        : (violation.rider_image_path
                            ? `<img src="${riderSrc}" alt="Rider" class="modal-img">`
                            : '<div class="modal-img-placeholder"><span style="font-size: 4rem">📷</span><p>No rider image</p></div>'
                          )
                    }
                </div>
                
                <h3 class="modal-section-title">Plate Number</h3>
                <div class="evidence-image-large">
                    ${evStatus === 'expired' 
                        ? '<div class="modal-img-placeholder expired"><span style="font-size: 2.5rem">⏳</span><p>Plate Image Expired & Safely Removed</p><small style="color: var(--text-muted)">Historical metadata preserved</small></div>'
                        : (violation.plate_image_path
                            ? `<img src="${plateSrc}" alt="Plate" class="modal-img">`
                            : '<div class="modal-img-placeholder"><span style="font-size: 4rem">🚗</span><p>No plate image</p></div>'
                          )
                    }
                </div>
            </div>
            
            <div class="modal-right">
                <h3 class="modal-section-title">Violation Details</h3>
                
                <div class="detail-grid">
                    <div class="detail-item">
                        <label>Plate Number</label>
                        ${violation.plate_number
                            ? `<div class="detail-value">${escapeHtml(violation.plate_number)}</div>`
                            : `<div class="detail-value" style="color: var(--warning);">${violation.plate_image_path ? 'Check the plate image' : 'No plate captured'}</div>
                               <div style="display:flex; gap:.5rem; margin-top:.65rem;">
                                   <input id="manualPlateNumber" maxlength="10" placeholder="Enter verified plate number"
                                       style="flex:1; min-width:0; padding:.7rem; text-transform:uppercase; background:var(--bg-primary); border:1px solid var(--border); border-radius:var(--radius-md); color:var(--text-primary);">
                                   <button type="button" class="modal-btn modal-btn-secondary" id="savePlateNumberBtn" style="width:auto; margin:0;">Save</button>
                               </div>
                               <small style="display:block; margin-top:.4rem; color:var(--text-muted);">Enter 5–8 letters or digits only if you can verify the plate. Otherwise leave the field blank.</small>`}
                    </div>
                    
                    <div class="detail-item">
                        <label>Date & Time</label>
                        <div class="detail-value">${new Date(violation.violation_datetime).toLocaleString('en-US', {
                            year: 'numeric',
                            month: 'short',
                            day: 'numeric',
                            hour: '2-digit',
                            minute: '2-digit'
                        })}</div>
                    </div>
                    
                    <div class="detail-item">
                        <label>Location</label>
                        <div class="detail-value">${violation.camera_location}</div>
                    </div>
                    
                    <div class="detail-item">
                        <label>Violation Type</label>
                        <div class="detail-value">
                            <span class="badge badge-${violation.violation_type === 'no_helmet' ? 'no-helmet' : 'nutshell'}">
                                ${violation.violation_type.replace('_', ' ').toUpperCase()}
                            </span>
                        </div>
                    </div>

                    <div class="detail-item">
                        <label>Storage Lifecycle</label>
                        <div class="detail-value" style="display: flex; gap: 0.35rem; flex-wrap: wrap;">
                            <span class="badge badge-${evStatus}">${evStatus.toUpperCase()}</span>
                            ${isPreserved ? '<span class="badge badge-preserved">🔒 PRESERVED</span>' : ''}
                            ${isUnderReview ? '<span class="badge badge-review">🔍 UNDER REVIEW</span>' : ''}
                        </div>
                    </div>

                    ${violation.evidence_size ? `
                    <div class="detail-item">
                        <label>Evidence File Size</label>
                        <div class="detail-value">${(violation.evidence_size / 1024).toFixed(1)} KB</div>
                    </div>
                    ` : ''}
                </div>
                
                ${ltoData ? `
                    <div style="background: var(--bg-primary); padding: 1rem; border-radius: var(--radius-md); margin: 1rem 0; border-left: 3px solid ${ltoData.is_fully_registered ? 'var(--success)' : 'var(--warning)'};">
                        <h4 style="font-size: 0.9375rem; margin-bottom: 0.75rem; color: var(--accent-secondary);">📋 LTO Registration Info</h4>
                        <div style="display: grid; gap: 0.5rem; font-size: 0.875rem;">
                            <div style="display: flex; justify-content: space-between;">
                                <span style="color: var(--text-muted);">Owner:</span>
                                <strong>${escapeHtml(ltoData.owner_name)}</strong>
                            </div>
                            <div style="display: flex; justify-content: space-between; gap: 1rem;">
                                <span style="color: var(--text-muted);">Test mobile:</span>
                                <strong>${escapeHtml(ltoData.owner_contact || 'Not available')}</strong>
                            </div>
                            <div style="display: flex; justify-content: space-between; gap: 1rem;">
                                <span style="color: var(--text-muted);">Test email:</span>
                                <strong style="overflow-wrap:anywhere; text-align:right;">${escapeHtml(ltoData.owner_email || 'Not available')}</strong>
                            </div>
                            <div style="display: flex; justify-content: space-between;">
                                <span style="color: var(--text-muted);">Contact verification:</span>
                                <strong style="color:${ltoData.contact_verified ? 'var(--success)' : 'var(--warning)'};">${ltoData.contact_verified ? 'Verified test contact' : 'Not verified'}</strong>
                            </div>
                            <div style="display: flex; justify-content: space-between;">
                                <span style="color: var(--text-muted);">Status:</span>
                                <span style="color: ${ltoData.is_fully_registered ? 'var(--success)' : 'var(--warning)'}; font-weight: 600;">
                                    ${ltoData.validity_status}
                                </span>
                            </div>
                            ${!ltoData.is_fully_registered ? `
                                <div style="display: flex; justify-content: space-between;">
                                    <span style="color: var(--text-muted);">Missing:</span>
                                    <span style="color: var(--danger); font-weight: 600;">${ltoData.document_status}</span>
                                </div>
                            ` : ''}
                            ${ltoData.total_unpaid_fines > 0 ? `
                                <div style="display: flex; justify-content: space-between; margin-top: 0.5rem; padding-top: 0.5rem; border-top: 1px solid var(--border);">
                                    <span style="color: var(--text-muted);">Unpaid Fines:</span>
                                    <span style="color: var(--danger); font-weight: 600;">₱${parseFloat(ltoData.total_unpaid_fines).toLocaleString()}</span>
                                </div>
                            ` : ''}
                        </div>
                    </div>
                ` : (violation.plate_number && ltoLookupError ? `
                    <div style="background: rgba(239, 68, 68, 0.1); padding: 1rem; border-radius: var(--radius-md); margin: 1rem 0; border-left: 3px solid var(--danger);">
                        <p style="font-size: 0.875rem; color: var(--danger); margin: 0;">LTO lookup unavailable. Please try again.</p>
                    </div>
                ` : (violation.plate_number ? `
                    <div style="background: rgba(245, 158, 11, 0.1); padding: 1rem; border-radius: var(--radius-md); margin: 1rem 0; border-left: 3px solid var(--warning);">
                        <p style="font-size: 0.875rem; color: var(--text-muted); margin: 0;">ℹ️ No LTO record found</p>
                    </div>
                ` : ''))}
                
                <h3 class="modal-section-title">Evidence Protection & Storage Actions</h3>
                <div style="display: flex; gap: 0.5rem; margin-bottom: 1rem; flex-wrap: wrap;">
                    <button type="button" class="modal-btn ${isPreserved ? 'modal-btn-warning' : 'modal-btn-primary'}" id="togglePreserveBtn" style="flex: 1;">
                        ${isPreserved ? '🔓 Remove Preservation' : '🔒 Preserve Evidence'}
                    </button>
                    <button type="button" class="modal-btn modal-btn-secondary" id="toggleReviewBtn" style="flex: 1;">
                        ${isUnderReview ? '✓ Clear Review' : '🔍 Mark Under Review'}
                    </button>
                </div>

                <h3 class="modal-section-title">Violation Actions</h3>
                <button type="button" class="modal-btn modal-btn-primary" id="issueCitationBtn" ${violation.plate_number ? '' : 'disabled title="Verify and save the plate number first"'}
                    style="${violation.plate_number ? '' : 'opacity:.5; cursor:not-allowed;'}">${violation.plate_number ? 'Issue Citation' : 'Verify Plate Before Issuing Citation'}</button>
                ${ltoData ? `
                    <div style="display:flex; gap:.5rem; margin-top:.5rem;">
                        <button type="button" class="modal-btn modal-btn-secondary" id="sendTestSmsBtn"
                            ${['verified', 'issued'].includes(violation.status) && ltoData.contact_verified && ltoData.owner_contact ? '' : 'disabled'}
                            style="flex:1; ${['verified', 'issued'].includes(violation.status) && ltoData.contact_verified && ltoData.owner_contact ? '' : 'opacity:.5; cursor:not-allowed;'}">Send SMS</button>
                        <button type="button" class="modal-btn modal-btn-secondary" id="sendTestEmailBtn"
                            ${['verified', 'issued'].includes(violation.status) && ltoData.contact_verified && ltoData.owner_email ? '' : 'disabled'}
                            style="flex:1; ${['verified', 'issued'].includes(violation.status) && ltoData.contact_verified && ltoData.owner_email ? '' : 'opacity:.5; cursor:not-allowed;'}">Send Email</button>
                    </div>
                ` : ''}
                <button type="button" class="modal-btn modal-btn-warning" id="falsePositiveBtn">Mark as False Positive</button>
                <button type="button" class="modal-btn modal-btn-secondary" id="exportViolationBtn">📥 Export Data</button>
                
                <div style="margin-top: 1.5rem;">
                    <label style="display: block; margin-bottom: 0.5rem; font-weight: 600; color: var(--text-secondary);">Update Status</label>
                    <select id="statusUpdate" style="width: 100%; padding: 0.75rem; background: var(--bg-primary); border: 1px solid var(--border); border-radius: var(--radius-md); color: var(--text-primary); font-size: 0.875rem;">
                        <option value="pending" ${violation.status === 'pending' ? 'selected' : ''}>Pending Review</option>
                        <option value="verified" ${violation.status === 'verified' ? 'selected' : ''} ${violation.plate_number ? '' : 'disabled'}>Citation Issued${violation.plate_number ? '' : ' — verify plate first'}</option>
                        <option value="dismissed" ${violation.status === 'dismissed' ? 'selected' : ''}>Dismissed</option>
                    </select>
                    <button onclick="updateViolationStatus(${violation.id})" style="margin-top: 1rem; width: 100%; padding: 0.75rem; background: var(--accent-primary); color: white; border: none; border-radius: var(--radius-md); cursor: pointer; font-weight: 600; transition: background 0.2s;">
                        Update Status
                    </button>
                </div>
            </div>
        </div>
    `;

    const exportViolationBtn = document.getElementById('exportViolationBtn');
    if (exportViolationBtn) {
        exportViolationBtn.addEventListener('click', () => exportViolationCSV(violation, ltoData));
    }

    const savePlateBtn = document.getElementById('savePlateNumberBtn');
    if (savePlateBtn) {
        savePlateBtn.addEventListener('click', async () => {
            const input = document.getElementById('manualPlateNumber');
            const plateNumber = (input?.value || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
            if (!/^[A-Z0-9]{5,8}$/.test(plateNumber)) {
                showToast('Enter a valid plate number with 5 to 8 letters or digits');
                return;
            }
            try {
                const response = await window.iCaptureAuth.fetch(`${API_BASE}/violations/${violation.id}`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ plate_number: plateNumber })
                });
                const result = await response.json();
                if (!response.ok || !result.success) throw new Error(result.error || 'Update failed');
                violation.plate_number = plateNumber;
                showToast('Plate number verified and saved');
                await viewViolation(violation.id);
                fetchViolations();
                fetchAlerts();
            } catch (error) {
                showToast(error.message || 'Failed to save plate number');
            }
        });
    }

    const preserveBtn = document.getElementById('togglePreserveBtn');
    if (preserveBtn) {
        preserveBtn.addEventListener('click', async () => {
            if (window.togglePreservation) {
                const ok = await window.togglePreservation(violation.id, !isPreserved);
                if (ok) {
                    violation.is_preserved = !isPreserved;
                    showViolationModal(violation, ltoData);
                    if (typeof fetchViolations === 'function') fetchViolations();
                }
            }
        });
    }

    const reviewBtn = document.getElementById('toggleReviewBtn');
    if (reviewBtn) {
        reviewBtn.addEventListener('click', async () => {
            if (window.toggleReview) {
                const ok = await window.toggleReview(violation.id, !isUnderReview);
                if (ok) {
                    violation.is_under_review = !isUnderReview;
                    showViolationModal(violation, ltoData);
                    if (typeof fetchViolations === 'function') fetchViolations();
                }
            }
        });
    }

    const issueCitationBtn = document.getElementById('issueCitationBtn');
    if (issueCitationBtn) {
        issueCitationBtn.addEventListener('click', () => {
            const statusSelect = document.getElementById('statusUpdate');
            if (statusSelect) statusSelect.value = 'verified';
            updateViolationStatus(violation.id);
        });
    }

    const sendSimulatedNotification = async channel => {
        if (!confirm(`Record a simulated ${channel.toUpperCase()} delivery to the registered test contact?`)) return;
        try {
            const response = await window.iCaptureAuth.fetch(`${API_BASE}/lto/notifications/${violation.id}/send`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ channel })
            });
            const result = await response.json();
            if (!response.ok || !result.success) throw new Error(result.error || 'Notification failed');
            showToast(`${result.message}. Reference: ${result.data.notification_reference}`, 'success');
        } catch (error) {
            showToast(error.message || 'Could not record the simulated notification', 'error');
        }
    };
    document.getElementById('sendTestSmsBtn')?.addEventListener('click', () => sendSimulatedNotification('sms'));
    document.getElementById('sendTestEmailBtn')?.addEventListener('click', () => sendSimulatedNotification('email'));

    const falsePositiveBtn = document.getElementById('falsePositiveBtn');
    if (falsePositiveBtn) {
        falsePositiveBtn.addEventListener('click', () => {
            const statusSelect = document.getElementById('statusUpdate');
            if (statusSelect) statusSelect.value = 'dismissed';
            updateViolationStatus(violation.id);
        });
    }

    modal.classList.add('active');
}

// ========== UPDATE VIOLATION STATUS ==========
async function updateViolationStatus(id) {
    const newStatus = document.getElementById('statusUpdate').value;

    try {
        const response = await window.iCaptureAuth.fetch(`${API_BASE}/violations/${id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ status: newStatus })
        });

        const result = await response.json();

        if (result.success) {
            showToast('Status updated successfully');
            closeModal();
            fetchViolations();
            fetchAlerts();
        } else {
            showToast(result.error || 'Failed to update status');
        }
    } catch (error) {
        console.error('Error updating status:', error);
        showToast('Error updating status');
    }
}

// ========== REPORTS PAGE ==========
let currentReportRange = 'today';

async function fetchReportsData() {
    try {
        // Fetch dashboard stats
        const statsResponse = await fetch(`${API_BASE}/dashboard/stats`);
        const statsResult = await statsResponse.json();

        if (statsResult.success) {
            displayReportsStats(statsResult.data);
        }

        // Fetch violations for charts and table
        await updateReportsPage();
    } catch (error) {
        console.error('Error fetching reports data:', error);
    }
}

function displayReportsStats(data) {
    // Update stat cards
    const totalEl = document.getElementById('totalViolationsToday');
    const alertsEl = document.getElementById('activeAlerts');
    const citationsEl = document.getElementById('citationsIssued');

    const todayTotal = data.today?.total_violations || 0;
    const pendingCount = data.pending_count || 0;
    const verifiedCount = data.today?.verified || 0;

    if (totalEl) totalEl.textContent = todayTotal;
    if (alertsEl) alertsEl.textContent = pendingCount;
    if (citationsEl) citationsEl.textContent = verifiedCount;

    // Update percentage changes (simulate based on data)
    const violationsChangeEl = document.getElementById('violationsChange');
    const alertsChangeEl = document.getElementById('alertsChange');
    const citationsChangeEl = document.getElementById('citationsChange');

    if (violationsChangeEl) {
        const pct = todayTotal > 0 ? '+' + ((todayTotal / Math.max(todayTotal - 1, 1)) * 8.2).toFixed(1) : '+0';
        violationsChangeEl.textContent = `↑ ${pct}%`;
        violationsChangeEl.className = 'stat-change positive';
    }
    if (alertsChangeEl) {
        alertsChangeEl.textContent = `↓ -1.0%`;
        alertsChangeEl.className = 'stat-change negative';
    }
    if (citationsChangeEl) {
        const pct = verifiedCount > 0 ? '+2.8' : '+0';
        citationsChangeEl.textContent = `↑ ${pct}%`;
        citationsChangeEl.className = 'stat-change positive';
    }
}

function initCharts() {
    // Placeholder for chart initialization
    console.log('Charts initialized');
}

// ========== UTILITIES ==========
function formatDateTime(dateStr) {
    if (!dateStr) return '-';
    const date = new Date(dateStr);
    return date.toLocaleString('en-US', {
        month: '2-digit',
        day: '2-digit',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit'
    });
}

function formatLocalDate(date) {
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
}

function showToast(message, type = 'info') {
    const toast = document.getElementById('toast');
    toast.textContent = message;
    toast.className = 'toast show ' + type;

    setTimeout(() => {
        toast.classList.remove('show');
        toast.classList.remove(type);
    }, 4000);
}

function updatePageInfo(count) {
    const pageInfo = document.getElementById('pageInfo');
    if (pageInfo) {
        pageInfo.textContent = `Page ${currentPage}`;
    }

    const prevBtn = document.getElementById('prevPage');
    const nextBtn = document.getElementById('nextPage');

    if (prevBtn) prevBtn.disabled = currentPage === 1;
    if (nextBtn) nextBtn.disabled = count < itemsPerPage;
}

// ========== INITIALIZATION ==========
document.addEventListener('DOMContentLoaded', () => {
    // Initialize page navigation
    initPageNavigation();
    initCameraManagement();

    const notificationBell = document.getElementById('notificationBell');
    if (notificationBell) notificationBell.addEventListener('click', enableNotifications);

    const mobileMenuBtn = document.getElementById('mobileMenuBtn');
    const sidebar = document.querySelector('.sidebar');
    if (mobileMenuBtn && sidebar) {
        mobileMenuBtn.addEventListener('click', () => {
            const isOpen = sidebar.classList.toggle('is-open');
            mobileMenuBtn.setAttribute('aria-expanded', String(isOpen));
        });
        document.querySelectorAll('.nav-link').forEach(link => link.addEventListener('click', () => {
            sidebar.classList.remove('is-open');
            mobileMenuBtn.setAttribute('aria-expanded', 'false');
        }));
    }

    // Update datetime
    updateDateTime();
    setInterval(updateDateTime, 60000);

    // Load initial data for dashboard
    fetchAlerts();
    loadDashboardCameras();
    setInterval(() => {
        if (!document.hidden && document.getElementById('dashboard-page')?.classList.contains('active')) {
            loadDashboardCameras();
        }
    }, 10000);

    // Surface a saved violation without continuously flooding the backend.
    setInterval(() => {
        if (!document.hidden) fetchAlerts();
    }, 5000);

    // Search and filters
    const searchInput = document.getElementById('searchInput');
    if (searchInput) {
        searchInput.addEventListener('input', (e) => {
            currentFilters.search = e.target.value;
            currentPage = 1;
            fetchViolations();
        });
    }

    const statusFilter = document.getElementById('statusFilter');
    if (statusFilter) {
        statusFilter.addEventListener('change', (e) => {
            currentFilters.status = e.target.value;
            currentPage = 1;
            fetchViolations();
        });
    }

    // Pagination
    const prevBtn = document.getElementById('prevPage');
    const nextBtn = document.getElementById('nextPage');

    if (prevBtn) {
        prevBtn.addEventListener('click', () => {
            if (currentPage > 1) {
                currentPage--;
                fetchViolations();
            }
        });
    }

    if (nextBtn) {
        nextBtn.addEventListener('click', () => {
            currentPage++;
            fetchViolations();
        });
    }

    // Modal close
    const closeModalBtn = document.getElementById('closeModal');
    if (closeModalBtn) {
        closeModalBtn.addEventListener('click', closeModal);
    }

    const modal = document.getElementById('violationModal');
    if (modal) {
        modal.addEventListener('click', (e) => {
            if (e.target.id === 'violationModal') {
                closeModal();
            }
        });
    }

    // ========== REPORTS FILTER BUTTONS ==========
    document.querySelectorAll('.btn-filter').forEach(btn => {
        btn.addEventListener('click', () => {
            document.querySelectorAll('.btn-filter').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            currentReportRange = btn.getAttribute('data-range');
            updateReportsPage().catch(() => {
                showToast('Could not load report data. Please try again.', 'error');
            });
        });
    });

    // Export Report button
    const exportBtn = document.getElementById('exportReportBtn');
    if (exportBtn) {
        exportBtn.addEventListener('click', exportReportCSV);
    }
});

// ============================================
// REPORTS PAGE - CHARTS & ANALYTICS
// ============================================

let trendsChart = null;
let locationsChart = null;
let reportsViolationsData = [];

async function updateReportsPage() {
    await fetchReportsViolations();
    await initializeCharts();
    displayRecentCitations();
}

async function fetchReportsViolations() {
    try {
        const pageSize = 1000;
        const params = new URLSearchParams();

        // Apply date range filter
        const now = new Date();
        let dateFrom = null;

        switch (currentReportRange) {
            case 'today':
                dateFrom = new Date(now.getFullYear(), now.getMonth(), now.getDate());
                break;
            case '7days':
                dateFrom = new Date(now);
                dateFrom.setDate(dateFrom.getDate() - 6);
                break;
            case '90days':
                dateFrom = new Date(now);
                dateFrom.setDate(dateFrom.getDate() - 89);
                break;
            default:
                // 'custom' or no filter — show all
                break;
        }

        if (dateFrom) {
            params.append('date_from', formatLocalDate(dateFrom));
        }

        const allViolations = [];
        let offset = 0;
        let batch = [];

        do {
            params.set('limit', pageSize);
            params.set('offset', offset);

            const response = await fetch(`${API_BASE}/violations?${params}`);
            const result = await response.json();

            if (!response.ok || !result.success || !Array.isArray(result.data)) {
                throw new Error(result.error || `Export data request failed (${response.status})`);
            }

            batch = result.data;
            allViolations.push(...batch);
            offset += batch.length;
        } while (batch.length === pageSize);

        reportsViolationsData = allViolations;
        return reportsViolationsData;
    } catch (error) {
        console.error('Error fetching reports violations:', error);
        reportsViolationsData = [];
        throw error;
    }

    const locationFilter = document.getElementById('locationFilter');
    if (locationFilter) {
        locationFilter.addEventListener('change', (e) => {
            currentFilters.location = e.target.value;
            currentPage = 1;
            fetchViolations();
        });
    }
}

async function initializeCharts() {
    await initTrendsChart();
    await initLocationsChart();
}

async function initTrendsChart() {
    const ctx = document.getElementById('trendsChart');
    if (!ctx) return;

    try {
        let labels = [];
        let data = [];

        if (reportsViolationsData.length > 0) {
            // Group violations by date
            const dateGroups = {};
            reportsViolationsData.forEach(violation => {
                const date = new Date(violation.violation_datetime);
                const dateKey = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
                dateGroups[dateKey] = (dateGroups[dateKey] || 0) + 1;
            });

            // Sort by date and get entries
            const sortedEntries = Object.entries(dateGroups).sort((a, b) => {
                return new Date(a[0] + ', 2026') - new Date(b[0] + ', 2026');
            });

            labels = sortedEntries.map(e => e[0]);
            data = sortedEntries.map(e => e[1]);

            // Limit to last 30 data points for readability
            if (labels.length > 30) {
                labels = labels.slice(-30);
                data = data.slice(-30);
            }
        } else {
            // Fallback: Generate sample data
            const today = new Date();
            for (let i = 6; i >= 0; i--) {
                const date = new Date(today);
                date.setDate(date.getDate() - i);
                labels.push(date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }));
                data.push(Math.floor(Math.random() * 10) + 2);
            }
        }

        if (trendsChart) {
            trendsChart.destroy();
        }

        trendsChart = new Chart(ctx, {
            type: 'line',
            data: {
                labels: labels,
                datasets: [{
                    label: 'Violations Detected',
                    data: data,
                    borderColor: '#3b82f6',
                    backgroundColor: 'rgba(59, 130, 246, 0.08)',
                    borderWidth: 2.5,
                    fill: true,
                    tension: 0.4,
                    pointBackgroundColor: '#3b82f6',
                    pointBorderColor: '#1e293b',
                    pointBorderWidth: 2,
                    pointRadius: 4,
                    pointHoverRadius: 7,
                    pointHoverBackgroundColor: '#60a5fa',
                    pointHoverBorderColor: '#fff'
                }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                interaction: {
                    intersect: false,
                    mode: 'index'
                },
                plugins: {
                    legend: {
                        display: false
                    },
                    tooltip: {
                        backgroundColor: 'rgba(15, 23, 42, 0.95)',
                        titleColor: '#f1f5f9',
                        bodyColor: '#e2e8f0',
                        borderColor: '#334155',
                        borderWidth: 1,
                        padding: 12,
                        cornerRadius: 8,
                        displayColors: false,
                        callbacks: {
                            title: function (items) {
                                return items[0].label;
                            },
                            label: function (context) {
                                return `${context.parsed.y} violations`;
                            }
                        }
                    }
                },
                scales: {
                    y: {
                        beginAtZero: true,
                        ticks: {
                            color: '#334155',
                            stepSize: 2,
                            font: { size: 11 }
                        },
                        grid: {
                            color: 'rgba(148, 163, 184, 0.08)',
                            drawBorder: false
                        }
                    },
                    x: {
                        ticks: {
                            color: '#334155',
                            font: { size: 10 },
                            maxRotation: 45,
                            minRotation: 0
                        },
                        grid: { display: false }
                    }
                }
            }
        });
    } catch (error) {
        console.error('Error initializing trends chart:', error);
    }
}

async function initLocationsChart() {
    const ctx = document.getElementById('locationsChart');
    if (!ctx) return;

    try {
        const poctoyCount = reportsViolationsData.reduce((count, violation) => {
            const location = String(violation.camera_location || '').toLowerCase();
            return count + (location.includes('poctoy road') ? 1 : 0);
        }, 0);
        const locationData = {
            labels: ['Poctoy Road'],
            datasets: [{
                label: 'Poctoy Road',
                data: [poctoyCount],
                backgroundColor: '#3b82f6',
                borderColor: '#1e293b',
                borderWidth: 1,
                borderRadius: 4,
                barThickness: 28
            }]
        };

        if (locationsChart) {
            locationsChart.destroy();
        }

        locationsChart = new Chart(ctx, {
            type: 'bar',
            data: locationData,
            options: {
                responsive: true,
                maintainAspectRatio: false,
                indexAxis: 'y',
                plugins: {
                    legend: {
                        display: true,
                        position: 'top',
                        align: 'end',
                        labels: {
                            color: '#334155',
                            font: { size: 10 },
                            padding: 12,
                            usePointStyle: true,
                            pointStyle: 'rectRounded'
                        }
                    },
                    tooltip: {
                        backgroundColor: 'rgba(15, 23, 42, 0.95)',
                        titleColor: '#f1f5f9',
                        bodyColor: '#e2e8f0',
                        borderColor: '#334155',
                        borderWidth: 1,
                        padding: 12,
                        cornerRadius: 8
                    }
                },
                scales: {
                    x: {
                        stacked: true,
                        ticks: {
                            color: '#334155',
                            font: { size: 11 }
                        },
                        grid: {
                            color: 'rgba(148, 163, 184, 0.08)',
                            drawBorder: false
                        },
                        title: {
                            display: true,
                            text: 'Poctoy Road Incidents',
                            color: '#334155',
                            font: { size: 11 }
                        }
                    },
                    y: {
                        stacked: true,
                        ticks: {
                            color: '#334155',
                            font: { size: 11 }
                        },
                        grid: { display: false }
                    }
                }
            }
        });
    } catch (error) {
        console.error('Error initializing locations chart:', error);
    }
}

// ========== RECENT CITATIONS TABLE ==========
function displayRecentCitations() {
    const tbody = document.getElementById('citationsTableBody');
    if (!tbody) return;

    const violations = reportsViolationsData.slice(0, 20); // Show latest 20

    if (violations.length === 0) {
        tbody.innerHTML = '<tr><td colspan="5" class="no-data">No citations found for the selected period</td></tr>';
        return;
    }

    tbody.innerHTML = violations.map((v, index) => {
        const citationId = `C-${String(v.id).padStart(3, '0')}`;
        const gate = v.camera_location || 'Unknown';
        const violationType = (v.violation_type || 'no_helmet').replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
        const date = new Date(v.violation_datetime).toLocaleDateString('en-US', {
            month: 'short',
            day: 'numeric',
            year: 'numeric'
        });

        // Map status to badge class
        let badgeClass = 'badge-pending';
        let statusText = 'Pending';
        switch (v.status) {
            case 'verified':
                badgeClass = 'badge-issued';
                statusText = 'Issued';
                break;
            case 'dismissed':
                badgeClass = 'badge-rejected';
                statusText = 'Rejected';
                break;
            case 'issued':
                badgeClass = 'badge-issued';
                statusText = 'Issued';
                break;
            case 'pending':
            default:
                badgeClass = 'badge-pending';
                statusText = 'Pending';
                break;
        }

        return `
            <tr>
                <td><span class="citation-id" onclick="viewViolation(${v.id})">${citationId}</span></td>
                <td>${gate}</td>
                <td>${violationType}</td>
                <td>${date}</td>
                <td><span class="${badgeClass}">${statusText}</span></td>
            </tr>
        `;
    }).join('');
}

// ========== CSV EXPORT ==========
function escapeCSVCell(value) {
    let text = value === null || value === undefined ? '' : String(value);

    // Prevent spreadsheet applications from treating exported data as a formula.
    if (/^[\t\r\n ]*[=+\-@]/.test(text)) {
        text = `'${text}`;
    }

    return `"${text.replace(/"/g, '""')}"`;
}

function formatCSVDateTime(value) {
    if (!value) return '';

    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;

    return date.toLocaleString('en-PH', {
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false
    });
}

function createCSV(headers, rows) {
    return [headers, ...rows]
        .map(row => row.map(escapeCSVCell).join(','))
        .join('\r\n');
}

function downloadCSV(filename, headers, rows) {
    const csvContent = `\uFEFF${createCSV(headers, rows)}`;
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');

    link.href = url;
    link.download = filename;
    link.style.display = 'none';
    document.body.appendChild(link);
    link.click();
    link.remove();

    // Give the browser time to begin the download before releasing the object URL.
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function violationToCSVRow(violation) {
    return [
        `C-${String(violation.id).padStart(3, '0')}`,
        violation.violation_code || '',
        violation.plate_number || 'Manual verification required',
        (violation.violation_type || '').replace(/_/g, ' '),
        formatCSVDateTime(violation.violation_datetime),
        violation.status || 'pending',
        violation.camera_id || '',
        violation.camera_location || 'Unknown',
        violation.detection_confidence ?? '',
        violation.ocr_confidence ?? '',
        violation.notes || ''
    ];
}

const violationCSVHeaders = [
    'Citation ID',
    'Violation Code',
    'Plate Number',
    'Violation Type',
    'Date and Time',
    'Status',
    'Camera ID',
    'Location',
    'Detection Confidence',
    'OCR Confidence',
    'Notes'
];

function exportViolationCSV(violation, ltoData = null) {
    if (!violation) {
        showToast('No violation data to export', 'error');
        return;
    }

    const citationId = `C-${String(violation.id).padStart(3, '0')}`;
    const headers = [...violationCSVHeaders];
    const row = violationToCSVRow(violation);

    if (ltoData) {
        headers.push(
            'Registered Owner',
            'Vehicle',
            'Registration Status',
            'Registration Expiry',
            'Document Status',
            'Unpaid Fines'
        );
        row.push(
            ltoData.owner_name || '',
            [ltoData.vehicle_make, ltoData.vehicle_model, ltoData.vehicle_color].filter(Boolean).join(' '),
            ltoData.validity_status || ltoData.registration_status || '',
            formatCSVDateTime(ltoData.registration_expiry),
            ltoData.document_status || '',
            ltoData.total_unpaid_fines ?? ''
        );
    }

    downloadCSV(`icapture_${citationId}.csv`, headers, [row]);
    showToast(`${citationId} exported successfully!`, 'success');
}

async function exportReportCSV() {
    const exportBtn = document.getElementById('exportReportBtn');
    const originalLabel = exportBtn?.textContent;

    if (exportBtn) {
        exportBtn.disabled = true;
        exportBtn.textContent = 'Exporting...';
    }

    try {
        // Refresh first so the file always matches the currently selected period.
        await fetchReportsViolations();

        if (reportsViolationsData.length === 0) {
            showToast('No data to export for the selected period', 'info');
            return;
        }

        const rows = reportsViolationsData.map(violationToCSVRow);
        const today = formatLocalDate(new Date());
        const range = currentReportRange || 'all';

        downloadCSV(`icapture_report_${range}_${today}.csv`, violationCSVHeaders, rows);
        showToast(`${rows.length} record${rows.length === 1 ? '' : 's'} exported successfully!`, 'success');
    } catch (error) {
        console.error('Error exporting report:', error);
        showToast('Could not export the report. Please try again.', 'error');
    } finally {
        if (exportBtn) {
            exportBtn.disabled = false;
            exportBtn.textContent = originalLabel || 'Export Report';
        }
    }
}

