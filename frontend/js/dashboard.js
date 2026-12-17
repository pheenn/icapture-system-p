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
let viewedStorageKey = null;
let latestViolationCode = null;
let lastViewedViolationId = 0;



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
    showToast('Rider photo awaiting review', 'alert');

    // Play sound
    if (localStorage.getItem('icapture.sound') === 'on') {
        playAlertSound();
    }

    // Browser notification (if permitted)
    if ('Notification' in window && Notification.permission === 'granted') {
        new Notification('iCapture Alert', {
            body: `${count} helmet ${count === 1 ? 'check needs' : 'checks need'} review.`,
            icon: '/img/camera-mark.webp',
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

async function loadViewedState(account) {
    viewedStorageKey = account.reader_scope ? 'icapture.lastViewedViolationId.' + account.reader_scope : null;
    lastViewedViolationId = 0;
    latestViolationId = null;
    latestViolationCode = null;
    if (!viewedStorageKey) return;
    const scope = viewedStorageKey;
    try {
        const saved = JSON.parse(localStorage.getItem(viewedStorageKey) || 'null');
        if (!Number.isSafeInteger(saved?.id) || saved.id <= 0 || !saved.code) return;
        // A restore may reuse a numeric ID for a different incident.
        const response = await window.iCaptureAuth.fetch(API_BASE + '/violations/' + saved.id, {cache:'no-store'});
        if (response.ok && (await response.json()).data?.violation_code === saved.code && scope === viewedStorageKey) {
            lastViewedViolationId = saved.id;
        }
    } catch (_) { /* A missing watermark must not hide alerts. */ }
}
let viewedReady = window.iCaptureAuth.ready.then(loadViewedState).catch(() => {});
window.addEventListener('icapture-account', event => { viewedReady = loadViewedState(event.detail); });

function markViolationsViewed(viewedThroughId = latestViolationId) {
    updateViolationNavBadge(0);
    if (!Number.isFinite(viewedThroughId)) {
        // Handles a click made before the initial alerts request finishes.
        markFetchedViolationsAsViewed = true;
        return;
    }
    lastViewedViolationId = Math.max(lastViewedViolationId, viewedThroughId);
    try {
        if (viewedStorageKey && latestViolationCode && lastViewedViolationId === viewedThroughId) {
            localStorage.setItem(viewedStorageKey, JSON.stringify({id:viewedThroughId, code:latestViolationCode}));
        }
    } catch (error) {
        // The current page session still behaves correctly if storage is blocked.
    }
}

// ========== PAGE NAVIGATION ==========
function initPageNavigation() {
    const descriptions = {
        dashboard: ['Monitoring overview','Camera activity and helmet alerts across your monitoring sites.'],
        cameras: ['Cameras','Register roadside cameras and check their connections.'],
        footage: ['Footage tests','Run a recording through live helmet checks. Test alerts stay separate from traffic records.'],
        violations: ['Violations','Review rider evidence and update incident records.'],
        reports: ['Reports','Explore recorded incidents for a selected period.'],
        storage: ['Evidence storage','Manage disk capacity, retention policies, and evidence maintenance.'],
        settings: ['Settings','Manage browser preferences and administrator access.']
    };
    const nav = document.getElementById('navigation');
    const menu = document.getElementById('mobileMenuBtn');
    const scrim = document.querySelector('.nav-scrim');
    function closeNav(focus = false) {
        nav.classList.remove('is-open');
        menu.setAttribute('aria-expanded','false');
        scrim.hidden = true;
        if (focus) menu.focus();
    }
    menu.onclick = () => {
        const opening = !nav.classList.contains('is-open');
        nav.classList.toggle('is-open',opening);
        menu.setAttribute('aria-expanded',String(opening));
        scrim.hidden = !opening;
        if (opening) nav.querySelector('[aria-current="page"]')?.focus();
    };
    scrim.onclick = () => closeNav(true);
    nav.addEventListener('click', event => { if (event.target.closest('a')) closeNav(); });
    document.addEventListener('keydown', event => {
        if (!nav.classList.contains('is-open')) return;
        if (event.key === 'Escape') closeNav(true);
        if (event.key === 'Tab') {
            const items = Array.from(nav.querySelectorAll('a[href], button'));
            if (event.shiftKey && document.activeElement === items[0]) {
                event.preventDefault(); items.at(-1).focus();
            } else if (!event.shiftKey && document.activeElement === items.at(-1)) {
                event.preventDefault(); items[0].focus();
            }
        }
    });
    matchMedia('(min-width: 769px)').addEventListener('change', () => closeNav());
    function showPage(focus = true) {
        const key = location.hash.slice(1);
        if (key === 'workspace-title') { document.getElementById('workspace-title').focus(); return; }
        const page = Object.hasOwn(descriptions,key) ? key : 'dashboard';
        const [title,description] = descriptions[page];
        closeNav();
        for (const link of nav.querySelectorAll('[data-page]')) {
            link.classList.toggle('active',link.dataset.page === page);
            if (link.dataset.page === page) {
                link.setAttribute('aria-current','page');
                document.getElementById('crumb').textContent = link.querySelector('span').textContent;
            } else link.removeAttribute('aria-current');
        }
        for (const panel of document.querySelectorAll('.page-content')) {
            panel.classList.toggle('active',panel.id === page+'-page');
        }
        const heading = document.getElementById('workspace-title');
        heading.textContent = title;
        document.title = title+' | iCapture';
        document.getElementById('workspace-description').textContent = description;
        document.getElementById('overviewActions').hidden = page !== 'dashboard';
        if (focus) heading.focus({preventScroll:true});
        window.scrollTo(0,0);
        if (page !== 'footage') footageTests.leave();
        if (page !== 'dashboard') {
            const feeds = document.getElementById('dashboardCameraPairs');
            dashboardObserver?.disconnect();
            feeds.querySelectorAll('img.camera-stream').forEach(img=>img.removeAttribute('src'));
            delete feeds.dataset.signature;
        }
        if (page === 'dashboard') { fetchAlerts(); loadDashboardCameras(); liveReplay.refresh(); }
        else liveReplay.leave();
        if (page === 'cameras') loadCameras();
        if (page === 'footage') footageTests.refresh();
        if (page === 'violations') { markViolationsViewed(); loadLocations(); fetchViolations(); }
        if (page === 'reports') fetchReportsData();
        if (page === 'storage') loadStoragePageData();
    }
    window.addEventListener('hashchange', () => showPage());
    document.getElementById('overviewAdd').onclick = () => setTimeout(() => {
        resetCameraForm(); document.getElementById('cameraPairName').focus();
    },0);
    showPage(false);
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

function refreshNotificationControl() {
    const permission = 'Notification' in window ? Notification.permission : 'unavailable';
    const states = {default: 'Permission not requested', granted: 'Enabled',
        denied: 'Blocked in browser settings', unavailable: 'Unavailable in this browser'};
    document.getElementById('notificationState').textContent = states[permission];
    document.getElementById('notificationBell').hidden = permission !== 'default';
}

async function enableNotifications() {
    try {
        await Notification.requestPermission();
        refreshNotificationControl();
    } catch { document.getElementById('notificationState').textContent = 'Browser permission is unavailable'; }
}

function violationName(type) {
    return {no_helmet:'No helmet', improper_helmet:'Improper helmet', nutshell_helmet:'Nutshell helmet'}[type] ||
        String(type || 'Unknown').replaceAll('_',' ');
}

// ========== DASHBOARD - ALERTS TABLE ==========
async function fetchAlerts() {
    if (alertsRequestInFlight) return;
    alertsRequestInFlight = true;
    try {
        await viewedReady;
        const response = await fetch(`${API_BASE}/violations?limit=5&status=pending`);
        const result = await response.json();

        if (!response.ok || !result.success) throw new Error('Unable to load recent alerts');
        if (result.success) {
            const ids = result.data
                .map(violation => Number(violation.id))
                .filter(Number.isFinite);
            const newestId = ids.length ? Math.max(...ids) : 0;
            if (newestId >= (latestViolationId || 0)) {
                latestViolationCode = result.data.find(v => Number(v.id) === newestId)?.violation_code;
            }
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
                if (violationsPageActive && (!currentFilters.status || currentFilters.status === 'pending')) {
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
        lastAlertsData = null;
        document.getElementById('alertsTableBody').innerHTML = '<tr><td colspan="4" class="empty-line">Could not load alerts. <button class="text-button" onclick="fetchAlerts()">Retry</button></td></tr>';
    } finally {
        alertsRequestInFlight = false;
    }
}

function displayAlerts(alerts) {
    const tbody = document.getElementById('alertsTableBody');
    if (!tbody) return;

    if (alerts.length === 0) {
        tbody.innerHTML = '<tr><td colspan="4" class="empty-line">No pending alerts. New incidents will appear here.</td></tr>';
        return;
    }

    tbody.innerHTML = alerts.map(alert => `
        <tr>
            <td>${formatDateTime(alert.violation_datetime)}</td>
            <td><strong>${escapeHtml(alert.plate_number || 'Awaiting verification')}</strong></td>
            <td><span class="badge badge-no-helmet">${escapeHtml(violationName(alert.violation_type))}</span>
                ${alert.review_reason ? escapeHtml(alert.review_reason) : ''}</td>
            <td>${escapeHtml(alert.camera_id)}</td>
        </tr>
    `).join('');
}

// ========== VIOLATIONS PAGE ==========
let queryVersion = 0;
async function loadLocations() {
    const select = document.getElementById('locationFilter');
    try {
        const response = await window.iCaptureAuth.fetch('/api/violations/locations');
        const result = await response.json();
        if (!response.ok) throw new Error();
        select.replaceChildren(new Option('All locations',''));
        result.data.forEach(name => select.add(new Option(name,name)));
        if (currentFilters.location && !result.data.includes(currentFilters.location)) select.add(new Option(currentFilters.location,currentFilters.location));
        select.value = currentFilters.location;
    } catch { showToast('Location options could not be loaded.', 'error'); }
}
async function fetchViolations() {
    const version = ++queryVersion;
    const grid = document.getElementById('violationsGrid');
    grid.setAttribute('aria-busy', 'true');
    try {
        const params = new URLSearchParams({
            limit: itemsPerPage + 1,
            offset: (currentPage - 1) * itemsPerPage
        });

        if (currentFilters.dateRange) {
            const period = selectedPeriod(currentFilters.dateRange);
            params.set('date_from',period.start);
            params.set('date_to',period.end);
        }
        if (currentFilters.status) params.append('status', currentFilters.status);
        if (currentFilters.search) params.append('plate_number', currentFilters.search);
        if (currentFilters.location) params.append('location', currentFilters.location);

        const response = await window.iCaptureAuth.fetch(`${API_BASE}/violations/?${params}`, {
            signal: AbortSignal.timeout(12000)
        });
        const result = await response.json();

        if (version !== queryVersion) return;
        if (!response.ok || !result.success) throw new Error();
        // Dismissing or restoring the last item on a page can empty that page.
        if (!result.data.length && currentPage > 1) {
            currentPage--;
            return fetchViolations();
        }
        const dataString = JSON.stringify(result.data);
        if (dataString !== lastViolationsData) {
            lastViolationsData = dataString;
            displayViolationsGrid(result.data.slice(0,itemsPerPage));
        }
        updatePageInfo(result.count);
    } catch (error) {
        if (version !== queryVersion) return;
        lastViolationsData = null;
        grid.innerHTML = '<div class="empty-line" role="alert">Unable to load incidents. <button class="text-button" onclick="fetchViolations()">Retry</button></div>';
    } finally {
        if (version === queryVersion) grid.removeAttribute('aria-busy');
    }
}

function displayViolationsGrid(violations) {
    const grid = document.getElementById('violationsGrid');
    if (!grid) return;

    if (violations.length === 0) {
        const archived = currentFilters.status === 'dismissed';
        const message = archived ? 'No dismissed citations found.'
            : currentFilters.status ? 'No matching violations found.' : 'No active records found.';
        grid.innerHTML = `<div class="no-data">
            <p role="status">${message}</p>
            <button class="text-button" type="button">
                ${currentFilters.status ? 'View active records' : 'View dismissed citations'}
            </button>
        </div>`;
        grid.querySelector('button').onclick = () => {
            const filter = document.getElementById('statusFilter');
            filter.value = currentFilters.status ? '' : 'dismissed';
            filter.dispatchEvent(new Event('change'));
            filter.focus();
        };
        return;
    }

    grid.innerHTML = violations.map(v => `
        <div class="violation-card">
            <div class="violation-thumbnail">
                ${v.has_citation_photo || v.rider_image_path
            ? `<img src="${getEvidenceImageUrl(v.id, 'rider')}" alt="Rider" class="thumbnail-img">`
            : '<div class="thumbnail-placeholder">No rider image</div>'
        }
            </div>
            
            <div class="violation-info">
                <div class="violation-time">${formatDateTime(v.violation_datetime)}</div>
                <div class="violation-location">${escapeHtml(v.camera_location)}</div>
            </div>
            
            <div class="violation-plate">
                ${escapeHtml(v.plate_number) || (v.status === 'dismissed'
                    ? '<span class="subtle">No confirmed plate</span>'
                    : '<span style="color: var(--warning)">Manual verification required</span>')}
            </div>
            
            <span class="badge badge-${v.status}">${v.status.toUpperCase()}</span>
            
            <div class="violation-actions">
                <button type="button" class="btn-view" onclick="viewViolation(${v.id})">View Details</button>
                ${v.status === 'dismissed' ? `
                    <button type="button" class="button primary" data-restore="${v.id}"
                        aria-label="Restore citation ${v.id} to Pending Review">Restore</button>` : ''}
            </div>
        </div>
    `).join('');
}

// ========== VIEW VIOLATION MODAL ==========
async function viewViolation(id) {
    try {
        const response = await fetch(`${API_BASE}/violations/${id}`);
        const result = await response.json();

        if (!response.ok || !result.success) throw new Error(result.error || 'Could not load incident details.');
        // Opening a record never requests owner data.
        showViolationModal(result.data);
    } catch (error) {
        console.error('Error fetching violation:', error);
        showToast('Failed to load violation details');
    }
}

function getEvidenceImageUrl(violationId, imageType) {
    return `${API_BASE}/evidence/${encodeURIComponent(violationId)}/${encodeURIComponent(imageType)}`;
}

let healthPending = false;
async function loadDetectionState() {
    if (healthPending) return;
    healthPending = true;
    const element = document.getElementById('detectionState');
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 5000);
    try {
        const response = await window.iCaptureAuth.fetch('/api/health',{cache:'no-store',signal:controller.signal});
        if (!response.ok) throw new Error();
        const {detection, camera, models, warnings = []} = await response.json();
        if (!document.getElementById('dashboard-page').classList.contains('active')) return;
        document.getElementById('modelState').textContent = detection.state === 'warming_up'
            ? 'Warming up' : detection.models_ready ? 'Ready' : 'Unavailable';
        document.getElementById('modelNote').textContent = detection.models_ready
            ? 'Helmet '+(models?.helmet || 'unavailable')+' · Motorcycle '+(models?.motorcycle || 'unavailable')
                + (models?.plate ? ' · Plate YOLO '+models.plate+' · Tesseract '+models.tesseract : '')
            : 'Check the detector configuration';
        element.dataset.ready = String(detection.ready);
        const lines = [detection.message, ...warnings];
        const cards = new Map(Array.from(document.querySelectorAll('#dashboardCameraPairs .camera-card'),
                                         card => [card.dataset.cameraId, card]));
        for (const [id, row] of Object.entries(camera?.cameras || {})) {
            const feed = detection.feeds?.[id];
            const card = cards.get(id);
            const name = card?.querySelector('h3').textContent || id;
            if (card) updateCameraCard(card, {camera_id:id, camera_name:name, ...row});
            const parts = [name+' '+(row.state || (row.online ? 'online' : 'offline'))];
            if (row.online) {
                const distinct = row.preview_source_fps ?? row.preview_fps;
                parts.push('capture '+row.capture_fps+' fps', 'preview '+distinct+' fps');
                if (row.preview_width) parts.push(row.preview_width+'×'+row.preview_height);
                if (row.state === 'stalled') parts.push('last frame '+row.frame_age_seconds+' s ago');
                if (row.ai_state) parts.push('AI '+row.ai_state.replaceAll('_', ' '));
                if (feed?.completed_fps != null) parts.push(feed.completed_fps+' fps analyzed');
                if (feed?.fresh && feed.reason === 'No motorcycle') parts.push('No motorcycle detected');
                if (feed?.frame_age_p95_ms != null) parts.push('p95 frame age '+Math.round(feed.frame_age_p95_ms)+' ms');
            }
            lines.push(parts.join(' · '));
        }
        element.textContent = lines.join(' · ');
    } catch {
        element.dataset.ready = 'false';
        document.getElementById('modelState').textContent = 'Unknown';
        document.getElementById('modelNote').textContent = 'Status unavailable';
        element.textContent = 'Unable to check monitoring status.';
    } finally {
        clearTimeout(timeout);
        healthPending = false;
    }
}

async function loadPendingCount() {
    try {
        const response = await window.iCaptureAuth.fetch('/api/dashboard/stats');
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error();
        document.getElementById('pendingCount').textContent = result.data.pending_count;
    } catch { document.getElementById('pendingCount').textContent = '—'; }
}

function isReplayRegistration(camera) {
    return !!camera && (camera.test_only === true ||
        (['127.0.0.1','::1','localhost'].includes(camera.ip_address) &&
         Number(camera.rtsp_port) === 8554 && /^\/?test\/?$/.test(camera.rtsp_path || '')));
}

async function loadDashboardCameras() {
    loadDetectionState();
    loadPendingCount();
    const container = document.getElementById('dashboardCameraPairs');
    if (!container) return;
    try {
        const response = await fetch(`${API_BASE}/cameras/pairs`);
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error(result.error || 'Unable to load cameras');
        if (!document.getElementById('dashboard-page').classList.contains('active')) return;
        const pairs=(result.data || []).filter(pair =>
            pair.main_camera && Number(pair.main_camera.active_status) && !isReplayRegistration(pair.main_camera))
            .map(pair => isReplayRegistration(pair.plate_camera) ? {...pair, plate_camera:null} : pair);
        const cameras = (result.data || []).flatMap(p=>[p.main_camera,p.plate_camera])
            .filter(c => c && !isReplayRegistration(c));
        document.getElementById('cameraCount').textContent = cameras.filter(c=>c.online).length;
        document.getElementById('cameraNote').textContent = cameras.length ? cameras.length+' registered' : 'No cameras registered';
        // Reconnect only the changed feed. Rebuilding every <img> here resets
        // healthy multipart connections when a different camera goes offline.
        const signature=JSON.stringify(pairs.map(p => [p.pair_id,p.pair_name,p.location,p.direction,p.main_camera?.camera_id,p.plate_camera?.camera_id,p.main_camera?.camera_name,p.plate_camera?.camera_name]));
        if (container.dataset.signature === signature) {
            const cards = container.querySelectorAll('.camera-card');
            const sources = pairs.flatMap(p=>[p.main_camera,p.plate_camera]).filter(Boolean);
            sources.forEach((camera, index) => updateCameraCard(cards[index], camera));
            return;
        }
        container.dataset.signature=signature;
        container.innerHTML=pairs.length ? pairs.map(pair => `<section class="dashboard-camera-pair"><h3>${escapeHtml(pair.pair_name)} <small>${escapeHtml(pair.direction || '')} · ${escapeHtml(pair.location)}</small></h3><div class="camera-feeds-grid">${dashboardCameraCard(pair.main_camera,'MAIN / HELMET')}${dashboardCameraCard(pair.plate_camera,'PLATE / OCR')}</div></section>`).join('') : '<div class="no-feed"><div class="no-feed-text"><span class="camera-outline" aria-hidden="true"><svg class="icon"><use href="#ic-cameras"></use></svg></span><h3>No active camera feed</h3><p>Connect a roadside camera to see live footage here.</p><a class="text-link" href="#cameras">Camera registrations &rarr;</a></div><div class="feed-art" aria-hidden="true"></div></div>';
        observeDashboardStreams(container);
    } catch (error) {
        console.error('Could not load dashboard cameras:', error);
        delete container.dataset.signature;
        dashboardObserver?.disconnect();
        document.getElementById('cameraCount').textContent = '—';
        document.getElementById('cameraNote').textContent = 'Connection status unavailable';
        container.innerHTML='<p class="empty-line">Camera feeds could not be loaded. <button class="text-button" onclick="loadDashboardCameras()">Retry</button></p>';
    }
}

function updateCameraCard(card, camera) {
    const image = card.querySelector('img.camera-stream');
    const changed = camera.generation != null && card.dataset.generation != null &&
        String(camera.generation) !== card.dataset.generation;
    if (camera.generation != null) card.dataset.generation = camera.generation;
    if (Boolean(camera.online) !== Boolean(image) || image?.hidden || (changed && image)) {
        if (image) {
            dashboardObserver?.unobserve(image);
            image.removeAttribute('src');
        }
        const template = document.createElement('template');
        template.innerHTML = dashboardCameraCard(camera, card.querySelector('.camera-role').textContent);
        const updated = template.content.firstElementChild;
        card.replaceWith(updated);
        card = updated;
        if (camera.generation != null) card.dataset.generation = camera.generation;
        observeDashboardStreams(card, false);
    }
    if (camera.online && camera.state) {
        const badge = card.querySelector('.live-badge');
        const stalled = camera.state === 'stalled';
        badge.classList.toggle('online', !stalled);
        badge.lastChild.textContent = stalled ? 'STALLED' : 'ONLINE';
    }
}

function dashboardCameraCard(camera, role) {
    if (!camera) return '';
    const online=Boolean(camera?.online);
    return `<article class="camera-card" data-camera-id="${escapeHtml(camera.camera_id)}"><div class="camera-card-header"><div><span class="camera-role">${role}</span><h3>${escapeHtml(camera.camera_name)}</h3></div><span class="live-badge ${online ? 'online' : ''}"><span class="live-dot" aria-hidden="true"></span>${online ? 'ONLINE' : 'OFFLINE'}</span></div><div class="camera-viewport">${online ? `<img alt="Live preview for ${escapeHtml(camera.camera_name)}" class="camera-stream" data-lazy-preview="${API_BASE}/cameras/${encodeURIComponent(camera.camera_id)}/preview">` : ''}<div class="camera-offline" ${online ? 'hidden' : ''}>Camera Offline</div></div></article>`;
}

let dashboardObserver;
function observeDashboardStreams(container, reset = true) {
    if (reset) dashboardObserver?.disconnect();
    const images = container.querySelectorAll('[data-lazy-preview]');
    if (reset && 'IntersectionObserver' in window) {
        dashboardObserver = new IntersectionObserver(entries => {
            for (const {target, isIntersecting} of entries) {
                if (isIntersecting && !target.hasAttribute('src')) target.src = target.dataset.lazyPreview;
                if (!isIntersecting) target.removeAttribute('src');
            }
        }, {rootMargin: '200px'});
    }
    for (const img of images) {
        img.addEventListener('error', () => {
            if (!img.hasAttribute('src')) return;
            img.hidden = true;
            img.removeAttribute('src');
            dashboardObserver?.unobserve(img);
            img.nextElementSibling.textContent = 'Preview interrupted. Reconnecting…';
            img.nextElementSibling.hidden = false;
        });
        if (dashboardObserver) dashboardObserver.observe(img);
        else img.src = img.dataset.lazyPreview;
    }
}

// ========== MANAGED IP CAMERAS ==========
function escapeHtml(value) {
    return String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
}

function resetCameraForm(pair = null) {
    const form = document.getElementById('cameraForm');
    if (!form) return;
    form.reset();
    document.getElementById('cameraFormFeedback').hidden = true;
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
        document.getElementById(`${prefix}CameraProtocol`).value=camera?.protocol || 'rtsp';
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
    form.querySelectorAll('[data-test-form-camera]').forEach(b => { b.hidden = !pair?.[b.dataset.testFormCamera+'_camera']; });
    document.getElementById('cameraPairName').focus();
}

async function loadCameras() {
    const list = document.getElementById('cameraList');
    if (!list) return;
    try {
        const response = await fetch(`${API_BASE}/cameras/pairs`);
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error(result.error || 'Could not load cameras');
        const pairs=result.data || [];
        const health = await window.iCaptureAuth.fetch('/api/health').then(r=>r.json()).catch(()=>({}));
        for (const pair of pairs) {
            if (pair.main_camera) pair.main_camera.analyzing = health.detection?.feeds?.[pair.main_camera.camera_id]?.fresh;
        }
        const signature = JSON.stringify(pairs.map(p => [p.pair_id, p.pair_name, p.direction, p.location, p.active_status,
            ...[p.main_camera, p.plate_camera].map(c => c && [c.camera_id, c.camera_name, c.ip_address, c.rtsp_port, c.stream_type, c.online, c.analyzing])]));
        list._pairs = pairs;
        if (list.dataset.signature === signature) return;
        list.dataset.signature = signature;
        list.innerHTML=pairs.length ? pairs.map(pair => `<article class="managed-pair-card"><header><div><h3>${escapeHtml(pair.pair_name)}</h3><p>${escapeHtml(pair.pair_id)} · ${escapeHtml(pair.direction)} · ${escapeHtml(pair.location)}</p></div><span class="pair-state ${pair.active_status ? 'online' : 'offline'}">${isReplayRegistration(pair.main_camera) ? 'Test only · excluded from monitoring' : pair.active_status ? 'Enabled' : 'Disabled'}</span></header><div class="managed-pair-cameras">${managedPairCamera(pair.main_camera,'Main Camera','Helmet Detection')}${managedPairCamera(pair.plate_camera,'Plate Camera','Plate Number Recognition')}</div><div class="camera-actions"><button class="btn btn-secondary" data-camera-action="test" ${isReplayRegistration(pair.main_camera) || !pair.main_camera?.active_status ? 'disabled' : ''} data-camera-id="${escapeHtml(pair.main_camera?.camera_id)}">Test Main</button>${pair.plate_camera ? `<button class="btn btn-secondary" data-camera-action="test" ${isReplayRegistration(pair.plate_camera) || !pair.plate_camera.active_status ? 'disabled' : ''} data-camera-id="${escapeHtml(pair.plate_camera.camera_id)}">Test Plate</button>` : ''}<button class="btn btn-secondary" data-camera-action="edit" data-pair-id="${escapeHtml(pair.pair_id)}">Edit Pair</button><button class="btn btn-secondary" data-camera-action="toggle" data-pair-id="${escapeHtml(pair.pair_id)}" data-active="${pair.active_status ? '0' : '1'}">${pair.active_status ? 'Deactivate' : 'Activate'}</button><button class="btn btn-danger" data-camera-action="delete" data-pair-id="${escapeHtml(pair.pair_id)}">Delete Pair</button></div></article>`).join('') : '<p class="no-data">No cameras registered. Add a main camera to begin monitoring.</p>';
    } catch (error) {
        delete list.dataset.signature;
        list.innerHTML = '<p class="camera-error">Camera registrations could not be loaded. <button type="button" class="text-button" data-camera-action="retry">Retry</button></p>';
    }
}

function managedPairCamera(camera,title,role) {
    if (!camera) return `<div class="managed-pair-camera missing"><h4>${title}</h4><p>Optional camera not configured</p></div>`;
    return `<div class="managed-pair-camera"><div><h4>${title}: ${escapeHtml(camera.camera_name)}</h4><p>${role}</p><small>${escapeHtml(camera.ip_address)}:${escapeHtml(camera.rtsp_port)} · ${escapeHtml(camera.stream_type)}</small></div><span class="camera-state ${camera.online ? 'online' : 'offline'}">${camera.analyzing && camera.online ? 'Analyzing' : camera.online ? 'Connected' : 'Disconnected'}</span></div>`;
}

async function cameraRequest(path, method, payload) {
    const options = {method};
    if (payload !== undefined) {
        options.headers = {'Content-Type': 'application/json'};
        options.body = JSON.stringify(payload);
    }
    const response = await window.iCaptureAuth.fetch(API_BASE + '/cameras/' + path, options);
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.success) throw new Error(result.error || 'Camera request failed. Try again.');
    return result;
}

function cameraFormValues(prefix) {
    const value = name => document.getElementById(prefix + 'Camera' + name).value;
    return {
        camera_name: value('Name'), ip_address: value('Ip'), protocol: value('Protocol'), rtsp_port: Number(value('Port')),
        rtsp_path: value('Path'), username: value('Username'), password: value('Password'), stream_type: value('Stream')
    };
}

function initCameraManagement() {
    const form = document.getElementById('cameraForm');
    const feedback = document.getElementById('cameraFormFeedback');
    const plate = document.getElementById('usePlateCamera');
    const list = document.getElementById('cameraList');
    const addButton = document.getElementById('showCameraForm');
    const pairById = id => list._pairs?.find(pair => pair.pair_id === id);
    const testCamera = id => cameraRequest(encodeURIComponent(id) + '/test', 'POST');

    plate.addEventListener('change', () => {
        const fields = document.getElementById('plateCameraFields');
        fields.hidden = fields.disabled = !plate.checked;
    });
    addButton.addEventListener('click', () => resetCameraForm());
    document.getElementById('cancelCameraForm').addEventListener('click', () => {
        form.hidden = true;
        addButton.focus();
    });
    form.querySelectorAll('[data-test-form-camera]').forEach(button => button.addEventListener('click', async () => {
        const pair = pairById(document.getElementById('cameraPairId').value);
        const camera = pair?.[button.dataset.testFormCamera + '_camera'];
        if (!camera) return;
        button.disabled = true;
        try {
            const result = await testCamera(camera.camera_id);
            showToast(result.message || 'Checking the connection.');
        } catch (error) {
            showToast(error.message, 'error');
        } finally {
            button.disabled = false;
        }
    }));
    form.addEventListener('submit', async event => {
        event.preventDefault();
        const submit = form.querySelector('[type=submit]');
        if (submit.disabled) return;
        submit.disabled = true;
        feedback.hidden = true;
        const id = document.getElementById('cameraPairId').value;
        const payload = {
            pair_name: document.getElementById('cameraPairName').value,
            location: document.getElementById('cameraLocation').value,
            direction: document.getElementById('cameraDirection').value,
            active_status: document.getElementById('cameraActive').checked,
            main_camera: cameraFormValues('main'),
            plate_camera: plate.checked ? cameraFormValues('plate') : null
        };
        try {
            await cameraRequest(id ? 'pairs/' + encodeURIComponent(id) : 'pairs', id ? 'PUT' : 'POST', payload);
            form.hidden = true;
            addButton.focus();
            showToast('Camera pair saved. Connections are being checked.', 'success');
            await loadCameras();
        } catch (error) {
            feedback.textContent = error.message || 'Could not save the camera. Try again.';
            feedback.hidden = false;
        } finally {
            submit.disabled = false;
        }
    });
    list.addEventListener('click', async event => {
        const button = event.target.closest('[data-camera-action]');
        if (!button) return;
        const {cameraAction: action, pairId, cameraId} = button.dataset;
        if (action === 'retry') return loadCameras();
        if (action === 'edit') return resetCameraForm(pairById(pairId));
        const enable = button.dataset.active === '1';
        if (action === 'delete' && !confirm('Delete this camera registration? Its historical violations and evidence will remain available.')) return;
        if (action === 'toggle' && !confirm((enable ? 'Activate' : 'Deactivate') + ' this camera pair?')) return;
        button.disabled = true;
        try {
            const path = 'pairs/' + encodeURIComponent(pairId);
            let result;
            if (action === 'test') result = await testCamera(cameraId);
            if (action === 'delete') result = await cameraRequest(path, 'DELETE');
            if (action === 'toggle') result = await cameraRequest(path + '/active', 'PATCH', {active_status: enable});
            showToast(result.message || 'Camera pair updated.', 'success');
            await loadCameras();
        } catch (error) {
            showToast(error.message, 'error');
        } finally {
            button.disabled = false;
        }
    });
}

// ========== CLOSE MODAL ==========
let incidentGallery;

function releaseReviewPhoto() {
    incidentGallery?.destroy();
    incidentGallery = null;
}

function closeModal() {
    const modal = document.getElementById('violationModal');
    if (modal) {
        modal.close();
        modal.classList.remove('active');
        releaseReviewPhoto();
    }
}

function showViolationModal(violation, ltoData = null, ltoLookupError = null) {
    const modal = document.getElementById('violationModal');
    const modalBody = document.getElementById('modalBody');

    const evStatus = violation.evidence_status || 'active';
    const isPreserved = Boolean(violation.is_preserved);
    const isUnderReview = Boolean(violation.is_under_review);
    const dismissed = violation.status === 'dismissed';

    const riderSrc = getEvidenceImageUrl(violation.id, 'rider');
    const views = violation.rider_views || [];
    const retained = Boolean(violation.has_citation_photo);
    const plateSrc = getEvidenceImageUrl(violation.id, 'plate');
    const suggested = !violation.plate_number && violation.plate_suggestion;
    releaseReviewPhoto();

    modalBody.innerHTML = `
        ${dismissed ? `
            <div class="dismissed-notice">
                <span class="badge badge-dismissed">Dismissed</span>
                <button type="button" class="button primary" data-restore="${violation.id}">Restore to Pending Review</button>
            </div>` : ''}
        <div class="modal-layout">
            <div class="modal-left">
                <div class="rider-heading">
                    <h3 class="modal-section-title">Rider photos</h3>
                    <span>${escapeHtml((violation.review_reason || '').replace('Single photo','One detection'))}</span>
                </div>
                <div id="incidentPhotos"></div>
                ${dismissed ? '' : `
                <p id="reviewPhotoHint" role="status"></p>
                <label class="inspect-choice"><input type="checkbox" id="approveRiderPhoto" disabled>
                    <span>I inspected this photo and verified the helmet violation, motorcycle and plate.</span></label>`}

                <h3 class="modal-section-title">Plate image</h3>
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
                            ? `<div class="detail-value">${escapeHtml(violation.plate_number)} · Confirmed</div>`
                            : dismissed ? '<div class="detail-value">No confirmed plate</div>'
                            : `<div class="detail-value" style="color:var(--warning)">${suggested ? 'Unconfirmed suggestion' :
                                violation.plate_image_path ? 'Read the plate image manually' : 'No plate captured'}</div>`}
                        ${!dismissed && violation.status !== 'issued' && !retained ? `
                            <div class="plate-entry">
                                <input id="manualPlateNumber" aria-label="Plate number" aria-describedby="plateHint" maxlength="10"
                                       placeholder="Enter plate" autocomplete="off" spellcheck="false"
                                       value="${escapeHtml(violation.plate_number || suggested || '')}">
                                <button type="button" class="modal-btn modal-btn-primary" id="savePlateNumberBtn">Confirm plate</button>
                            </div>
                            <small id="plateHint" role="status">Check the image and correct any errors. Confirming runs a simulated LTO lookup.</small>` : ''}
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
                        <div class="detail-value">${escapeHtml(violation.camera_location)}</div>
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
                
                ${!dismissed && violation.plate_number && !ltoData ? '<button type="button" class="text-button" id="lookupPlate">Look up confirmed plate in simulated LTO</button>' : ''}
                ${ltoData ? `
                    <div data-plate-owner style="background: var(--bg-primary); padding: 1rem; border-radius: var(--radius-md); margin: 1rem 0; border-left: 3px solid ${ltoData.is_fully_registered ? 'var(--success)' : 'var(--warning)'};">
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
                                    ${escapeHtml(ltoData.validity_status)}
                                </span>
                            </div>
                            ${!ltoData.is_fully_registered ? `
                                <div style="display: flex; justify-content: space-between;">
                                    <span style="color: var(--text-muted);">Missing:</span>
                                    <span style="color: var(--danger); font-weight: 600;">${escapeHtml(ltoData.document_status)}</span>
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
                ` : (violation.plate_number && ltoLookupError === false ? `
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
                ${dismissed ? '' : `
                <button type="button" class="modal-btn modal-btn-primary" id="issueCitationBtn" ${violation.plate_number ? '' : 'disabled title="Verify and save the plate number first"'}
                    style="${violation.plate_number ? '' : 'opacity:.5; cursor:not-allowed;'}">${violation.plate_number ? 'Issue Citation' : 'Verify Plate Before Issuing Citation'}</button>
                ${ltoData ? `
                    <div data-plate-owner style="display:flex; gap:.5rem; margin-top:.5rem;">
                        <button type="button" class="modal-btn modal-btn-secondary" id="sendTestSmsBtn"
                            ${['verified', 'issued'].includes(violation.status) && ltoData.contact_verified && ltoData.owner_contact ? '' : 'disabled'}
                            style="flex:1; ${['verified', 'issued'].includes(violation.status) && ltoData.contact_verified && ltoData.owner_contact ? '' : 'opacity:.5; cursor:not-allowed;'}">Send SMS</button>
                        <button type="button" class="modal-btn modal-btn-secondary" id="sendTestEmailBtn"
                            ${['verified', 'issued'].includes(violation.status) && ltoData.contact_verified && ltoData.owner_email ? '' : 'disabled'}
                            style="flex:1; ${['verified', 'issued'].includes(violation.status) && ltoData.contact_verified && ltoData.owner_email ? '' : 'opacity:.5; cursor:not-allowed;'}">Send Email</button>
                    </div>
                ` : ''}
                <button type="button" class="modal-btn modal-btn-warning" id="falsePositiveBtn">Mark as False Positive</button>`}
                <button type="button" class="modal-btn modal-btn-secondary" id="exportViolationBtn">📥 Export Data</button>

                ${dismissed ? '' : `
                <div style="margin-top: 1.5rem;">
                    <label style="display: block; margin-bottom: 0.5rem; font-weight: 600; color: var(--text-secondary);">Update Status</label>
                    <select aria-label="Incident status" id="statusUpdate" style="width: 100%; padding: 0.75rem; background: var(--bg-primary); border: 1px solid var(--border); border-radius: var(--radius-md); color: var(--text-primary); font-size: 0.875rem;">
                        <option value="pending" ${violation.status === 'pending' ? 'selected' : ''}>Pending Review</option>
                        <option value="verified" ${violation.status === 'verified' ? 'selected' : ''} ${violation.plate_number ? '' : 'disabled'}>Verified${violation.plate_number ? '' : ' — verify plate first'}</option>
                        <option value="issued" ${violation.status === 'issued' ? 'selected' : ''} ${violation.plate_number ? '' : 'disabled'}>Citation issued${violation.plate_number ? '' : ' — verify plate first'}</option>
                        <option value="dismissed">Dismissed</option>
                    </select>
                    <button type="button" id="updateStatusBtn" class="modal-btn modal-btn-primary" style="margin-top: 1rem;">
                        Update Status
                    </button>
                </div>`}
            </div>
        </div>
    `;

    const approval = document.getElementById('approveRiderPhoto');
    const issueButton = document.getElementById('issueCitationBtn');
    const statusSelect = document.getElementById('statusUpdate');
    const plateInput = document.getElementById('manualPlateNumber');
    const lookupButton = document.getElementById('lookupPlate');
    const savePlateBtn = document.getElementById('savePlateNumberBtn');
    async function lookupOwner(button) {
        const current = violation.plate_number;
        button.disabled = true;
        button.textContent = 'Checking simulated LTO…';
        if (plateInput) plateInput.disabled = true;
        if (savePlateBtn) savePlateBtn.disabled = true;
        let result;
        try {
            const response = await window.iCaptureAuth.fetch(`${API_BASE}/lto/violations/${violation.id}/lookup`, {
                method: 'POST', headers: {'Content-Type':'application/json'},
                body: JSON.stringify({confirmed_plate: current}), signal: AbortSignal.timeout(12000)
            });
            if (response.ok) result = await response.json();
        } catch { /* Confirmation is independent of the optional simulation. */ }
        if (button.isConnected && modal.open && violation.plate_number === current) {
            showViolationModal(violation, result?.data || null, !result?.success);
        }
    }
    lookupButton?.addEventListener('click', () => lookupOwner(lookupButton));
    function syncApproval() {
        if (dismissed) return;
        const plateChanged = plateInput && plateInput.value !== (violation.plate_number || '');
        if (lookupButton) lookupButton.disabled = Boolean(plateChanged || plateInput?.disabled);
        if (savePlateBtn) savePlateBtn.disabled = plateInput.disabled || !plateInput.value.trim() || !plateChanged;
        modalBody.querySelectorAll('[data-plate-owner]').forEach(el => { el.hidden = Boolean(plateChanged); });
        document.getElementById('exportViolationBtn').disabled = Boolean(plateChanged && violation.plate_number);
        approval.disabled = !approval.dataset.digest || !violation.plate_number || plateChanged
            || approval.dataset.supplementary === 'true';
        if (approval.disabled) approval.checked = false;
        const ready = approval.checked && !approval.disabled && Boolean(violation.plate_number);
        issueButton.disabled = !ready;
        issueButton.style.opacity = ready ? '' : '.5';
        for (const value of ['issued', 'verified']) {
            statusSelect.querySelector(`option[value="${value}"]`).disabled = !ready;
        }
    }
    approval?.addEventListener('change', syncApproval);
    plateInput?.addEventListener('input', syncApproval);
    syncApproval();
    const sources = views.length ? [...views] : [null];
    if (retained && views.length && !views.some(view => view.approved)) sources.unshift(null);
    const items = sources.map((view, index) => {
        const approved = retained && (!view || Boolean(view.approved));
        const context = Boolean(view?.context_only);
        const time = view ? new Date(view.captured_at * 1000).toLocaleTimeString([], {
            hour: '2-digit', minute: '2-digit', second: '2-digit', fractionalSecondDigits: 3, hourCycle: 'h23'
        }) : '';
        const name = 'Photo '+Number(view?.slot || index+1);
        const offset = context ? view.captured_at - views[0].captured_at : 0;
        return {
            url: view && !approved ? riderSrc+'?view='+Number(view.slot) : riderSrc,
            title: approved ? 'Approved citation photo' : context ? 'Nearby frame' : name,
            short: approved ? 'Approved' : context ? 'Nearby' : name,
            time: context ? Math.abs(offset).toFixed(2)+' s '+(offset < 0 ? 'before' : 'after') : time,
            blur: view?.blur_warning ?? violation.head_blur_warning,
            approved, context
        };
    });
    incidentGallery = RiderGallery.mount(document.getElementById('incidentPhotos'), items, {
        authenticated: true,
        initial: Math.max(0, items.findIndex(item => item.approved)),
        description: views.length ? 'Detection photos show the motorcycle on the left and a head close-up on the right.' : '',
        onChange(item, digest) {
            if (dismissed) return;
            approval.checked = false;
            delete approval.dataset.digest;
            delete approval.dataset.plate;
            const comparison = item.context || (retained && !item.approved);
            approval.dataset.supplementary = String(comparison);
            if (digest && !comparison) {
                approval.dataset.digest = digest;
                approval.dataset.plate = violation.plate_number || '';
            }
            document.getElementById('reviewPhotoHint').textContent = comparison
                ? retained ? 'The approved photo stays with this citation.' : 'Choose a detection photo to enable approval.'
                : !violation.plate_number ? 'Confirm the plate number to enable photo approval.' : '';
            syncApproval();
        }
    });
    const exportViolationBtn = document.getElementById('exportViolationBtn');
    if (exportViolationBtn) {
        exportViolationBtn.addEventListener('click', () => exportViolationCSV(violation, ltoData));
    }

    if (savePlateBtn) {
        savePlateBtn.addEventListener('click', async () => {
            const input = document.getElementById('manualPlateNumber');
            const hint = document.getElementById('plateHint');
            const plateNumber = input.value.toUpperCase().replace(/[ -]/g, '');
            if (!/^[A-Z0-9]{5,8}$/.test(plateNumber)) {
                hint.textContent = 'Enter 5 to 8 letters or digits. Spaces and hyphens are optional.';
                input.focus();
                return;
            }
            input.disabled = savePlateBtn.disabled = true;
            ltoData = null;
            modalBody.querySelectorAll('[data-plate-owner]').forEach(el => el.remove());
            savePlateBtn.textContent = 'Confirming…';
            try {
                const response = await window.iCaptureAuth.fetch(`${API_BASE}/violations/${violation.id}`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({plate_number:plateNumber, confirm_plate:true, previous_plate:violation.plate_number || null}),
                    signal: AbortSignal.timeout(12000)
                });
                const result = await response.json();
                if (!response.ok || !result.success) {
                    hint.textContent = response.status === 409 ? 'The record changed. Reopen it before confirming.'
                        : 'Could not confirm the plate. Check the number and try again.';
                    return;
                }
                if (violation.status === 'verified' && violation.plate_number !== result.plate_number) violation.status = 'pending';
                violation.plate_number = result.plate_number;
                showToast('Plate confirmed');
                fetchViolations();
                fetchAlerts();
                if (savePlateBtn.isConnected && modal.open) {
                    showViolationModal(violation);
                    await lookupOwner(document.getElementById('lookupPlate'));
                }
            } catch {
                hint.textContent = 'Could not verify the save. Reopen the alert to check before retrying.';
            } finally {
                if (savePlateBtn.isConnected) {
                    input.disabled = false;
                    savePlateBtn.textContent = 'Confirm plate';
                    syncApproval();
                }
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

    function saveDecision(button, status) {
        statusSelect.value = status;
        updateViolationStatus(violation.id, violation.status, status, button);
    }
    issueButton?.addEventListener('click', () => {
        if (confirm('Issue a citation for this reviewed incident?')) saveDecision(issueButton, 'issued');
    });
    document.getElementById('updateStatusBtn')?.addEventListener('click', event =>
        saveDecision(event.currentTarget, statusSelect.value));
    document.getElementById('falsePositiveBtn')?.addEventListener('click', event =>
        saveDecision(event.currentTarget, 'dismissed'));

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

    modal.classList.add('active');
    if (!modal.open) modal.showModal();
    document.getElementById('closeModal').focus();
}

// ========== UPDATE VIOLATION STATUS ==========
async function updateViolationStatus(id, previousStatus, newStatus, button) {
    const modal = button.closest('#violationModal');
    const container = button.closest('#modalBody, .violation-card');
    if (container.getAttribute('aria-busy') === 'true') return;
    container.querySelector('.decision-error')?.remove();
    function showError(message) {
        if (!button.isConnected || (modal && !modal.open)) return showToast(message, 'error');
        const error = document.createElement('p');
        error.className = 'decision-error';
        error.setAttribute('role', 'alert');
        error.textContent = message;
        (modal ? button : button.closest('.violation-actions')).after(error);
    }
    const payload = {status: newStatus, previous_status: previousStatus};
    if (newStatus === 'verified' || newStatus === 'issued') {
        const approval = document.getElementById('approveRiderPhoto');
        if (!approval?.checked || approval.disabled || !approval.dataset.plate) {
            showError('Inspect the rider photo and verify the plate before continuing.');
            return;
        }
        Object.assign(payload, {photo_approved: true, reviewed_photo: approval.dataset.digest,
                               reviewed_plate: approval.dataset.plate});
    }

    const restoring = previousStatus === 'dismissed';
    const label = button.textContent;
    container.setAttribute('aria-busy', 'true');
    button.disabled = true;
    button.textContent = restoring ? 'Restoring…' : 'Saving…';
    try {
        const response = await window.iCaptureAuth.fetch(`${API_BASE}/violations/${id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
            signal: AbortSignal.timeout(12000)
        });

        const result = await response.json();
        if (response.status !== 409 && (!response.ok || !result.success)) {
            showError(response.status === 403 ? 'Sign in again as an administrator to save changes.'
                : 'Could not save the decision. Reopen the record and try again.');
            return;
        }
        if (modal?.open && button.isConnected) closeModal();
        if (response.status === 409) {
            showToast(result.error || 'This record changed. Check its current status.', 'error');
        } else {
            showToast(restoring ? 'Restored to Pending Review.'
                : newStatus === 'dismissed' ? 'Archived. Find this citation under Dismissed.'
                : 'Status updated successfully', 'success');
        }
        const grid = document.getElementById('violationsGrid');
        const row = document.activeElement.closest('.violation-card') || button.closest('.violation-card');
        const index = Array.from(grid.children).indexOf(row);
        fetchAlerts();
        await fetchViolations();
        if (index >= 0 && !row.isConnected && document.activeElement === document.body) {
            const next = grid.children[Math.min(index, grid.children.length - 1)];
            (next?.querySelector('.btn-view') || document.getElementById('statusFilter')).focus();
        }
    } catch {
        showError('Could not confirm the change. Refresh the list before trying again.');
    } finally {
        container.removeAttribute('aria-busy');
        button.disabled = false;
        button.textContent = label;
    }
}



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

let toastTimer;
function showToast(message, type = 'info') {
    const toast = document.getElementById('toast');
    toast.textContent = message;
    toast.className = 'toast show ' + type;

    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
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
    if (nextBtn) nextBtn.disabled = count <= itemsPerPage;
}

// ========== INITIALIZATION ==========
document.addEventListener('DOMContentLoaded', () => {
    initCameraManagement();
    initPageNavigation();
    const bell = document.getElementById('notificationBell');
    bell.onclick = enableNotifications;
    refreshNotificationControl();
    const sound = document.getElementById('soundAlerts');
    sound.checked = localStorage.getItem('icapture.sound') === 'on';
    sound.onchange = () => localStorage.setItem('icapture.sound', sound.checked ? 'on' : 'off');
    for (const [id, key] of [['dateRangeFilter','dateRange'],['locationFilter','location']]) {
        document.getElementById(id).onchange = event => {
            currentFilters[key] = event.target.value;
            currentPage = 1;
            fetchViolations();
        };
    }

    // Update datetime
    updateDateTime();
    setInterval(updateDateTime, 60000);

    // Refresh the short rolling rates independently of registrations and counts.
    setInterval(() => {
        if (!document.hidden && document.getElementById('dashboard-page').classList.contains('active')) {
            loadDetectionState();
        }
    }, 1000);

    setInterval(() => {
        if (document.hidden) return;
        if (document.getElementById('dashboard-page').classList.contains('active')) loadDashboardCameras();
        if (document.getElementById('cameras-page').classList.contains('active')) loadCameras();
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
            document.getElementById('violationsHeading').textContent =
                currentFilters.status === 'dismissed' ? 'Dismissed citations' : 'Review queue';
            lastViolationsData = null;
            document.getElementById('violationsGrid').innerHTML =
                '<div class="empty-line" role="status">Loading records…</div>';
            currentPage = 1;
            fetchViolations();
        });
    }

    for (const id of ['violationsGrid', 'modalBody']) {
        document.getElementById(id).addEventListener('click', event => {
            const button = event.target.closest('[data-restore]');
            if (button) updateViolationStatus(button.dataset.restore, 'dismissed', 'pending', button);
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

    if (modal) modal.addEventListener('close', () => {
        if (!modal.open) {
            modal.classList.remove('active');
            releaseReviewPhoto();
        }
    });
});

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

    if (ltoData && violation.plate_number && String(ltoData.plate_number).toUpperCase().replace(/[^A-Z0-9]/g, '') === violation.plate_number) {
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
