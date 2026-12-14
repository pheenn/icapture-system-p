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
        const response = await fetch('/api/storage/status');
        if (!response.ok) {
            if (response.status === 401) {
                window.location.href = '/admin_login.html';
                return;
            }
            throw new Error(`HTTP error ${response.status}`);
        }

        const data = await response.json();
        if (!data.success) throw new Error(data.error || 'Failed to fetch status');

        renderStorageOverview(data);
    } catch (error) {
        console.error('Failed to load storage status:', error);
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
        banner.className = `storage-banner banner-${level}`;
        let bannerIcon = '✅';
        let bannerTitle = 'Storage Operational';
        let bannerMsg = 'Disk capacity and evidence storage are within healthy operational thresholds.';

        if (level === 'emergency') {
            bannerIcon = '🚨';
            bannerTitle = 'EMERGENCY: Storage Capacity Critical (≥95%)';
            bannerMsg = 'Automated purge of expired evidence has run. External storage expansion or administrator cleanup recommended immediately.';
        } else if (level === 'critical') {
            bannerIcon = '⚠️';
            bannerTitle = 'CRITICAL: High Storage Consumption (≥90%)';
            bannerMsg = 'System disk usage is critically high. Archive and cleanup policies should be reviewed.';
        } else if (level === 'warning') {
            bannerIcon = '⚡';
            bannerTitle = 'WARNING: Storage Threshold Approaching (≥80%)';
            bannerMsg = 'Storage consumption is elevated. Managed lifecycle archiving is active.';
        }

        banner.innerHTML = `
            <div class="banner-icon">${bannerIcon}</div>
            <div class="banner-content">
                <h4>${bannerTitle}</h4>
                <p>${bannerMsg}</p>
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
        if (forecastDaysEl) forecastDaysEl.textContent = 'Gathering Data...';
        if (forecastDailyRateEl) forecastDailyRateEl.textContent = 'Calculating rate...';
        if (forecastObsDaysEl) forecastObsDaysEl.textContent = forecast.reason || 'Minimum 3 managed records required.';
        if (forecastDisclaimerEl) forecastDisclaimerEl.textContent = 'Forecast requires observation history before computing days remaining.';
    }
}

// ========== HISTORICAL STATISTICS ==========
async function fetchStorageStats() {
    try {
        const response = await fetch('/api/storage/statistics');
        if (!response.ok) return;
        const result = await response.json();
        if (!result.success) return;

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
        console.error('Failed to load historical storage stats:', e);
    }
}

// ========== STORAGE SETTINGS ==========
async function fetchStorageSettings() {
    try {
        const response = await fetch('/api/storage/settings');
        if (!response.ok) return;
        const result = await response.json();
        if (!result.success) return;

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
        console.error('Failed to load storage settings:', e);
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
        const response = await fetch('/api/storage/settings', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        const result = await response.json();
        if (result.success) {
            showToast('Storage settings updated successfully!', 'success');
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
        const res = await fetch('/api/storage/archive', { method: 'POST' });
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
        if (btn) { btn.disabled = false; btn.textContent = '📦 Run Archive Now'; }
    }
}

async function runManualCleanup() {
    if (!confirm('Run recoverable cleanup now? Quarantines and removes evidence past archive retention.')) return;
    const btn = document.getElementById('manualCleanupBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Cleaning...'; }

    try {
        const res = await fetch('/api/storage/cleanup', { method: 'POST' });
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
        if (btn) { btn.disabled = false; btn.textContent = '🧹 Run Cleanup Now'; }
    }
}

async function runManualReconcile() {
    const btn = document.getElementById('manualReconcileBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Reconciling...'; }

    try {
        const res = await fetch('/api/storage/reconcile', { method: 'POST' });
        const data = await res.json();
        if (data.success) {
            const count = (data.reconciled_issues || []).length;
            showToast(`Reconciliation complete. ${count} item(s) resolved.`, 'success');
            await loadStoragePageData();
        } else {
            showToast(data.error || 'Reconciliation failed', 'error');
        }
    } catch (err) {
        showToast('Network error during reconciliation', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = '🔄 Reconcile Storage'; }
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

        const response = await fetch(url);
        if (!response.ok) return;
        const result = await response.json();
        if (!result.success) return;

        const logs = result.data || [];
        if (logs.length === 0) {
            tbody.innerHTML = '<tr><td colspan="5" class="no-data">No audit log entries found.</td></tr>';
            return;
        }

        tbody.innerHTML = logs.map(l => {
            let detailsText = '';
            try {
                const parsed = typeof l.details === 'string' ? JSON.parse(l.details) : l.details;
                detailsText = JSON.stringify(parsed);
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
        console.error('Failed to load audit logs:', e);
    }
}

function escapeHtml(str) {
    if (!str) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

// ========== PRESERVATION & REVIEW API HELPERS ==========
async function togglePreservation(violationId, shouldPreserve) {
    try {
        const method = shouldPreserve ? 'POST' : 'DELETE';
        const res = await fetch(`/api/violations/${violationId}/preserve`, { method });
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
        const res = await fetch(`/api/violations/${violationId}/review`, { method });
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
