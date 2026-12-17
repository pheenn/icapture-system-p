/**
 * iCapture Storage Management Dashboard JavaScript
 * Handles real-time storage monitoring, retention policy settings,
 * manual archive/cleanup triggers, forecast display, and audit trails.
 */

// Utility function to format bytes to human readable format
function formatBytes(bytes, decimals = 2) {
    if (bytes === 0 || !bytes) return '0 B';
    const k = 1024;
    const dm = decimals < 0 ? 0 : decimals;
    const sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(dm)) + ' ' + sizes[i];
}

function storageNotice(section, retry, error) {
    const notices = document.getElementById('storageErrors');
    const id = 'storage-notice-'+section.toLowerCase().replaceAll(' ','-');
    document.getElementById(id)?.remove();
    if (!error) return;
    const row = document.createElement('div');
    row.id = id;
    row.textContent = section+' could not be loaded. ';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'text-button';
    button.textContent = 'Retry';
    button.onclick = () => retry();
    row.append(button);
    notices.append(row);
}

async function loadStoragePageData() {
    try {
        await Promise.all([
            fetchStorageStatus(),
            fetchStorageStats(),
            fetchStorageSettings(),
            fetchAuditLogs()
        ]);
    } catch (err) {
        console.error('Error loading storage page data:', err);
    }
}

// ========== STORAGE STATUS & MONITORING ==========
async function fetchStorageStatus() {
    try {
        const response = await window.iCaptureAuth.fetch('/api/storage/status');
        if (!response.ok) {
            if (response.status === 401) {
                window.location.href = '/admin_login.html';
                return;
            }
            throw new Error(`HTTP error ${response.status}`);
        }

        const data = await response.json();
        if (!data.success) throw new Error(data.error || 'Failed to fetch status');

        storageNotice('Disk usage',fetchStorageStatus);
        renderStorageOverview(data);
    } catch (error) {
        storageNotice('Disk usage',fetchStorageStatus,error);
        document.getElementById('storageAlertBanner').hidden = true;
    }
}

function renderStorageOverview(data) {
    const disk = data.disk;
    const icapture = data.icapture;
    const level = data.warning_level || 'normal';
    const forecast = data.forecast || {};

    // 1. Alert Banner
    const banner = document.getElementById('storageAlertBanner');
    if (banner) {
        banner.hidden = false;
        banner.className = `storage-banner banner-${level}`;
        const titles = {normal:'Disk capacity is healthy', warning:'Disk usage warning',
            critical:'Disk usage is critical', emergency:'Disk capacity emergency'};
        const bannerTitle = titles[level] || 'Disk usage';
        const bannerMsg = disk.usage_percent+'% of disk capacity is in use. '+(
            level === 'normal' ? 'Usage is within the configured thresholds.' :
                'Review evidence retention and available disk space.');
        banner.innerHTML = `
            <span class="capacity-dot" aria-hidden="true"></span>
            <div class="banner-content">
                <h4>${bannerTitle}</h4>
                <p>${bannerMsg}</p>
                ${typeof data.preserve_new === 'boolean' ? `<p>New evidence ${data.preserve_new ? 'starts on hold' : 'follows retention dates'}.
                    Automatic archive ${data.auto_archive ? 'on' : 'off'}, automatic cleanup ${data.auto_cleanup ? 'on' : 'off'}.
                    Emergency processing respects both settings and existing holds.</p>`
                    : '<p>Restart the updated server to see the effective retention policy and inspect storage.</p>'}
            </div>
            ${data.archive_on_different_volume ? '<span class="badge badge-secondary" style="margin-left:auto;">Separate Archive Volume Detected</span>' : ''}
        `;
    }

    // 2. Server Disk Capacity
    const diskPercentEl = document.getElementById('diskUsagePercent');
    const diskProgressBar = document.getElementById('diskProgressBar');
    const diskUsedText = document.getElementById('diskUsedText');
    const diskFreeText = document.getElementById('diskFreeText');
    const diskTotalText = document.getElementById('diskTotalText');

    if (diskPercentEl) diskPercentEl.textContent = `${disk.usage_percent}%`;
    if (diskProgressBar) {
        diskProgressBar.style.width = `${Math.min(disk.usage_percent, 100)}%`;
        diskProgressBar.className = `progress-bar-fill fill-${level}`;
    }
    if (diskUsedText) diskUsedText.textContent = formatBytes(disk.used);
    if (diskFreeText) diskFreeText.textContent = formatBytes(disk.free);
    if (diskTotalText) diskTotalText.textContent = formatBytes(disk.total);

    // 3. ICapture Directories
    const activeDirSizeEl = document.getElementById('activeDirSize');
    const activeDirFilesEl = document.getElementById('activeDirFiles');
    const archiveDirSizeEl = document.getElementById('archiveDirSize');
    const archiveDirFilesEl = document.getElementById('archiveDirFiles');
    const legacyDirSizeEl = document.getElementById('legacyDirSize');
    const legacyDirFilesEl = document.getElementById('legacyDirFiles');
    const totalIcaptureSizeEl = document.getElementById('totalIcaptureSize');
    const totalIcaptureFilesEl = document.getElementById('totalIcaptureFiles');

    if (activeDirSizeEl) activeDirSizeEl.textContent = formatBytes(icapture.active_dir_size);
    if (activeDirFilesEl) activeDirFilesEl.textContent = `${icapture.active_file_count.toLocaleString()} files`;
    if (archiveDirSizeEl) archiveDirSizeEl.textContent = formatBytes(icapture.archive_dir_size);
    if (archiveDirFilesEl) archiveDirFilesEl.textContent = `${icapture.archive_file_count.toLocaleString()} files`;
    if (legacyDirSizeEl) legacyDirSizeEl.textContent = formatBytes(icapture.legacy_dir_size);
    if (legacyDirFilesEl) legacyDirFilesEl.textContent = `${icapture.legacy_file_count.toLocaleString()} files`;
    if (totalIcaptureSizeEl) totalIcaptureSizeEl.textContent = formatBytes(icapture.total_size);
    if (totalIcaptureFilesEl) totalIcaptureFilesEl.textContent = `${icapture.total_file_count.toLocaleString()} files`;

    // 4. Forecast Display (Calendar days)
    const forecastDaysEl = document.getElementById('forecastDaysRemaining');
    const forecastDailyRateEl = document.getElementById('forecastDailyRate');
    const forecastObsDaysEl = document.getElementById('forecastObservationDays');
    const forecastDisclaimerEl = document.getElementById('forecastDisclaimer');

    if (forecast.has_forecast) {
        if (forecastDaysEl) forecastDaysEl.textContent = `~${forecast.estimated_days_remaining.toLocaleString()} Days`;
        if (forecastDailyRateEl) forecastDailyRateEl.textContent = formatBytes(forecast.average_evidence_per_calendar_day) + '/calendar day';
        if (forecastObsDaysEl) forecastObsDaysEl.textContent = `Based on ${forecast.observation_calendar_days} calendar days (${forecast.managed_violations_in_period} violations)`;
        if (forecastDisclaimerEl) forecastDisclaimerEl.textContent = forecast.disclaimer;
    } else {
        if (forecastDaysEl) forecastDaysEl.textContent = 'Insufficient history';
        if (forecastDailyRateEl) forecastDailyRateEl.textContent = 'Awaiting evidence history';
        if (forecastObsDaysEl) forecastObsDaysEl.textContent = forecast.reason || 'Minimum 3 managed records required.';
        if (forecastDisclaimerEl) forecastDisclaimerEl.textContent = 'Forecast requires observation history before computing days remaining.';
    }
}

// ========== HISTORICAL STATISTICS ==========
async function fetchStorageStats() {
    try {
        const response = await window.iCaptureAuth.fetch('/api/storage/statistics');
        if (!response.ok) throw new Error('Request failed');
        const result = await response.json();
        if (!result.success) throw new Error('Request failed');

        storageNotice('Storage history',fetchStorageStats);
        const data = result.data;
        const totalGenEl = document.getElementById('statTotalGenerated');
        const avgPerViolEl = document.getElementById('statAvgPerViolation');
        const thisMonthEl = document.getElementById('statThisMonthGenerated');
        const managedCountEl = document.getElementById('statManagedViolationsCount');

        if (totalGenEl) totalGenEl.textContent = formatBytes(data.total_generated);
        if (avgPerViolEl) avgPerViolEl.textContent = formatBytes(data.avg_per_violation);
        if (thisMonthEl) thisMonthEl.textContent = formatBytes(data.this_month_generated);
        if (managedCountEl) managedCountEl.textContent = data.managed_violations_count.toLocaleString();
    } catch (e) {
        storageNotice('Storage history',fetchStorageStats,e);
    }
}

// ========== STORAGE SETTINGS ==========
async function fetchStorageSettings() {
    const form = document.getElementById('storageSettingsForm');
    if (form.dataset.dirty) return;
    document.getElementById('saveStorageSettingsBtn').disabled = true;
    try {
        const response = await window.iCaptureAuth.fetch('/api/storage/settings');
        if (!response.ok) throw new Error('Request failed');
        const result = await response.json();
        if (!result.success) throw new Error('Request failed');

        storageNotice('Storage policy',fetchStorageSettings);
        document.getElementById('policyFields').disabled = false;
        document.getElementById('saveStorageSettingsBtn').disabled = false;
        if (form.dataset.dirty) return;
        const s = result.data;
        setInputValue('setting_retention_days', s.retention_days);
        setInputValue('setting_archive_retention_days', s.archive_retention_days);
        setInputValue('setting_archive_storage_path', s.archive_storage_path || '');
        setInputValue('setting_duplicate_cooldown', s.duplicate_cooldown_seconds);
        setInputValue('setting_jpeg_quality', s.jpeg_quality);
        setInputValue('setting_max_image_width', s.max_image_width);
        setInputValue('setting_max_image_height', s.max_image_height);
        setInputValue('setting_warning_threshold', s.warning_threshold);
        setInputValue('setting_critical_threshold', s.critical_threshold);
        setInputValue('setting_emergency_threshold', s.emergency_threshold);

        setCheckboxValue('setting_auto_archive', s.auto_archive_enabled);
        setCheckboxValue('setting_auto_cleanup', s.auto_cleanup_enabled);
        setCheckboxValue('setting_image_compression', s.image_compression_enabled);
    } catch (e) {
        storageNotice('Storage policy',fetchStorageSettings,e);
        document.getElementById('policyFields').disabled = !form.dataset.dirty;
        document.getElementById('saveStorageSettingsBtn').disabled = !form.dataset.dirty;
    }
}

function setInputValue(id, val) {
    const el = document.getElementById(id);
    if (el) el.value = val;
}

function setCheckboxValue(id, val) {
    const el = document.getElementById(id);
    if (el) el.checked = Boolean(val);
}

async function saveStorageSettings(e) {
    if (e) e.preventDefault();

    const w = parseInt(document.getElementById('setting_warning_threshold').value);
    const c = parseInt(document.getElementById('setting_critical_threshold').value);
    const em = parseInt(document.getElementById('setting_emergency_threshold').value);

    if (!(w < c && c < em)) {
        showToast('Threshold hierarchy error: Warning must be less than Critical, which must be less than Emergency.', 'error');
        return;
    }

    const payload = {
        retention_days: parseInt(document.getElementById('setting_retention_days').value),
        archive_retention_days: parseInt(document.getElementById('setting_archive_retention_days').value),
        archive_storage_path: document.getElementById('setting_archive_storage_path').value.trim(),
        duplicate_cooldown_seconds: parseInt(document.getElementById('setting_duplicate_cooldown').value),
        jpeg_quality: parseInt(document.getElementById('setting_jpeg_quality').value),
        max_image_width: parseInt(document.getElementById('setting_max_image_width').value),
        max_image_height: parseInt(document.getElementById('setting_max_image_height').value),
        warning_threshold: w,
        critical_threshold: c,
        emergency_threshold: em,
        auto_archive_enabled: document.getElementById('setting_auto_archive').checked,
        auto_cleanup_enabled: document.getElementById('setting_auto_cleanup').checked,
        image_compression_enabled: document.getElementById('setting_image_compression').checked,
    };

    const saveBtn = document.getElementById('saveStorageSettingsBtn');
    if (saveBtn) {
        saveBtn.disabled = true;
        saveBtn.textContent = 'Saving...';
    }

    try {
        const response = await window.iCaptureAuth.fetch('/api/storage/settings', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        const result = await response.json();
        if (result.success) {
            delete document.getElementById('storageSettingsForm').dataset.dirty;
            showToast('Storage policy saved.', 'success');
            await loadStoragePageData();
        } else {
            showToast(result.error || 'Failed to save storage settings', 'error');
        }
    } catch (err) {
        showToast('Network error saving storage settings', 'error');
    } finally {
        if (saveBtn) {
            saveBtn.disabled = false;
            saveBtn.textContent = 'Save Storage Settings';
        }
    }
}

// ========== MAINTENANCE ACTIONS ==========
async function runManualArchive() {
    if (!confirm('Run manual archive now? Active evidence past active retention will be moved to archive.')) return;
    const btn = document.getElementById('manualArchiveBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Archiving...'; }

    try {
        const res = await window.iCaptureAuth.fetch('/api/storage/archive', { method: 'POST' });
        const data = await res.json();
        if (data.success) {
            showToast(`Archived ${data.archived_count} violations (${formatBytes(data.archived_bytes)} reclaimed)`, 'success');
            await loadStoragePageData();
        } else {
            showToast(data.error || 'Archive operation failed', 'error');
        }
    } catch (err) {
        showToast('Network error during archive trigger', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Run Archive Now'; }
    }
}

async function runManualCleanup() {
    if (!confirm('Delete evidence files past their archive retention period? The incident records will be retained.')) return;
    const btn = document.getElementById('manualCleanupBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Cleaning...'; }

    try {
        const res = await window.iCaptureAuth.fetch('/api/storage/cleanup', { method: 'POST' });
        const data = await res.json();
        if (data.success) {
            showToast(`Safely expired ${data.deleted_count} evidence files (${formatBytes(data.deleted_bytes)} freed)`, 'success');
            await loadStoragePageData();
        } else {
            showToast(data.error || 'Cleanup operation failed', 'error');
        }
    } catch (err) {
        showToast('Network error during cleanup trigger', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Run Cleanup Now'; }
    }
}

async function runManualReconcile() {
    const btn = document.getElementById('manualReconcileBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Inspecting...'; }

    try {
        const res = await window.iCaptureAuth.fetch('/api/storage/inspect', { method: 'POST' });
        const data = await res.json();
        if (data.success) {
            const issues = data.reconciled_issues || [];
            const count = issues.length;
            const report = document.getElementById('inspectionReport');
            report.hidden = !count;
            report.querySelector('summary').textContent = count + ' storage issue(s) to review';
            report.querySelector('ul').replaceChildren(...issues.map(issue => {
                const item = document.createElement('li');
                item.textContent = issue;
                return item;
            }));
            showToast(`Inspection found ${count} issue(s). No records or files changed.`, 'success');
            await loadStoragePageData();
        } else {
            showToast(data.error || 'Reconciliation failed', 'error');
        }
    } catch (err) {
        showToast('Network error during reconciliation', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Inspect Storage'; }
    }
}

// ========== AUDIT TRAIL ==========
async function fetchAuditLogs(offset = 0) {
    const tbody = document.getElementById('auditTrailTableBody');
    if (!tbody) return;

    try {
        const actionFilter = document.getElementById('auditActionFilter')?.value || '';
        let url = `/api/storage/audit-log?limit=25&offset=${offset}`;
        if (actionFilter) url += `&action=${encodeURIComponent(actionFilter)}`;

        const response = await window.iCaptureAuth.fetch(url);
        if (!response.ok) throw new Error('Request failed');
        const result = await response.json();
        if (!result.success) throw new Error('Request failed');

        storageNotice('Audit history',fetchAuditLogs);
        const logs = result.data || [];
        if (logs.length === 0) {
            tbody.innerHTML = '<tr><td colspan="5" class="no-data">No audit log entries found.</td></tr>';
            return;
        }

        tbody.innerHTML = logs.map(l => {
            let detailsText = '';
            try {
                const parsed = typeof l.details === 'string' ? JSON.parse(l.details) : l.details;
                detailsText = JSON.stringify(parsed) || '';
            } catch (e) {
                detailsText = l.details || '';
            }

            const dt = l.created_at ? new Date(l.created_at).toLocaleString() : '';
            return `
                <tr>
                    <td><strong>${escapeHtml(l.action)}</strong></td>
                    <td>${escapeHtml(l.target_type || '-')} ${l.target_id ? '#' + l.target_id : ''}</td>
                    <td><span class="audit-details" title="${escapeHtml(detailsText)}">${escapeHtml(detailsText.substring(0, 60))}${detailsText.length > 60 ? '...' : ''}</span></td>
                    <td><span class="badge badge-secondary">${escapeHtml(l.admin_user || 'System Worker')}</span></td>
                    <td><small style="color: var(--text-muted);">${dt}</small></td>
                </tr>
            `;
        }).join('');
    } catch (e) {
        storageNotice('Audit history',fetchAuditLogs,e);
        tbody.innerHTML = '<tr><td colspan="5" class="empty-line">Audit history unavailable.</td></tr>';
    }
}

// ========== PRESERVATION & REVIEW API HELPERS ==========
async function togglePreservation(violationId, shouldPreserve) {
    try {
        const method = shouldPreserve ? 'POST' : 'DELETE';
        const res = await window.iCaptureAuth.fetch(`/api/violations/${violationId}/preserve`, { method });
        const data = await res.json();
        if (res.ok && data.success) {
            showToast(data.message, 'success');
            return true;
        } else {
            showToast(data.error || 'Preservation operation failed', 'error');
            return false;
        }
    } catch (e) {
        showToast('Error setting preservation', 'error');
        return false;
    }
}

async function toggleReview(violationId, shouldReview) {
    try {
        const method = shouldReview ? 'POST' : 'DELETE';
        const res = await window.iCaptureAuth.fetch(`/api/violations/${violationId}/review`, { method });
        const data = await res.json();
        if (res.ok && data.success) {
            showToast(data.message, 'success');
            return true;
        } else {
            showToast(data.error || 'Review operation failed', 'error');
            return false;
        }
    } catch (e) {
        showToast('Error setting review status', 'error');
        return false;
    }
}

// Expose globally for dashboard integration
window.loadStoragePageData = loadStoragePageData;
window.runManualArchive = runManualArchive;
window.runManualCleanup = runManualCleanup;
window.runManualReconcile = runManualReconcile;
window.saveStorageSettings = saveStorageSettings;
window.fetchAuditLogs = fetchAuditLogs;
window.togglePreservation = togglePreservation;
window.toggleReview = toggleReview;

document.getElementById('storageSettingsForm').addEventListener('input', event => {
    event.currentTarget.dataset.dirty = 'true';
});
