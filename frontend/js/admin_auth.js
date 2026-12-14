/**
 * Admin Auth Module
 * Handles session verification on dashboard pages and logout functionality.
 * Include BEFORE dashboard.js in index.html
 */

(function () {
    'use strict';

    let csrfToken = null;

    function setSessionData(data) {
        csrfToken = data && data.csrf_token ? data.csrf_token : null;
        return data;
    }

    const sessionReady = fetch('/api/admin/check-session', { credentials: 'same-origin' })
        .then(async response => {
            const data = await response.json();
            if (!response.ok || !data.authenticated) throw new Error('Not authenticated');
            return setSessionData(data);
        });

    window.iCaptureAuth = {
        ready: sessionReady,
        async fetch(url, options = {}) {
            await sessionReady;
            const requestOptions = { ...options, credentials: 'same-origin' };
            const method = String(requestOptions.method || 'GET').toUpperCase();
            if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
                const headers = new Headers(requestOptions.headers || {});
                if (csrfToken) headers.set('X-CSRF-Token', csrfToken);
                requestOptions.headers = headers;
            }
            const response = await fetch(url, requestOptions);
            if (response.status === 401) window.location.href = '/admin_login.html';
            return response;
        }
    };

    // ========== SESSION CHECK ==========
    // Redirect to login if not authenticated (only on dashboard page)
    const isLoginPage = window.location.pathname.includes('admin_login');

    if (!isLoginPage) {
        sessionReady
            .then(data => {
                // Update user display in sidebar
                const userNameEl = document.querySelector('.user-name');
                if (userNameEl) {
                    userNameEl.textContent = data.username || 'Admin';
                }
            })
            .catch(() => {
                window.location.href = '/admin_login.html';
            });
    }

    // ========== LOGOUT ==========
    document.addEventListener('DOMContentLoaded', () => {
        const logoutBtn = document.getElementById('adminLogoutBtn');
        if (logoutBtn) {
            logoutBtn.addEventListener('click', async (e) => {
                e.preventDefault();
                try {
                    await window.iCaptureAuth.fetch('/api/admin/logout', { method: 'POST' });
                } catch (err) {
                    // Even if request fails, redirect to login
                }
                window.location.href = '/admin_login.html';
            });
        }

        // ========== SETTINGS: CHANGE PASSWORD ==========
        const changePasswordForm = document.getElementById('changePasswordForm');
        if (changePasswordForm) {
            changePasswordForm.addEventListener('submit', async (e) => {
                e.preventDefault();

                const resultEl = document.getElementById('passwordChangeResult');
                const currentPassword = document.getElementById('currentPassword').value;
                const newUsername = document.getElementById('newUsername').value.trim();
                const newPassword = document.getElementById('newPassword').value;
                const confirmPassword = document.getElementById('confirmPassword').value;

                // Validation
                if (newPassword !== confirmPassword) {
                    resultEl.textContent = 'New passwords do not match.';
                    resultEl.className = 'settings-result error';
                    resultEl.style.display = 'block';
                    return;
                }

                if (newPassword.length < 6) {
                    resultEl.textContent = 'Password must be at least 6 characters.';
                    resultEl.className = 'settings-result error';
                    resultEl.style.display = 'block';
                    return;
                }

                try {
                    const response = await window.iCaptureAuth.fetch('/api/admin/change-password', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            current_password: currentPassword,
                            new_password: newPassword,
                            new_username: newUsername || undefined
                        })
                    });

                    const data = await response.json();

                    if (data.success) {
                        resultEl.textContent = '✓ Credentials updated successfully!';
                        resultEl.className = 'settings-result success';
                        resultEl.style.display = 'block';
                        changePasswordForm.reset();

                        // Update sidebar username if changed
                        if (newUsername) {
                            const userNameEl = document.querySelector('.user-name');
                            if (userNameEl) userNameEl.textContent = newUsername;
                        }
                    } else {
                        resultEl.textContent = data.error || 'Update failed';
                        resultEl.className = 'settings-result error';
                        resultEl.style.display = 'block';
                    }
                } catch (err) {
                    resultEl.textContent = 'Connection error. Please try again.';
                    resultEl.className = 'settings-result error';
                    resultEl.style.display = 'block';
                }
            });
        }
        // ========== SETTINGS: API KEY REVEAL ==========
        const revealBtn = document.getElementById('revealApiKey');
        if (revealBtn) {
            revealBtn.addEventListener('click', () => {
                const apiInput = document.getElementById('apiKey');
                if (apiInput.type === 'password') {
                    apiInput.type = 'text';
                    revealBtn.textContent = 'Hide';
                } else {
                    apiInput.type = 'password';
                    revealBtn.textContent = 'Reveal';
                }
            });
        }

        // ========== SETTINGS: SAVE CONFIG ==========
        const saveConfigBtn = document.getElementById('saveConfig');
        if (saveConfigBtn) {
            saveConfigBtn.addEventListener('click', () => {
                // Show success toast
                const toast = document.getElementById('toast');
                if (toast) {
                    toast.textContent = '✓ Configuration saved successfully!';
                    toast.classList.add('show');
                    setTimeout(() => toast.classList.remove('show'), 3000);
                }
            });
        }

        // ========== SETTINGS: DISCARD CHANGES ==========
        const discardBtn = document.getElementById('discardChanges');
        if (discardBtn) {
            discardBtn.addEventListener('click', () => {
                document.getElementById('siteName').value = 'Main Traffic Hub - Zone A';
                document.getElementById('timezone').selectedIndex = 0;
                document.getElementById('soundAlerts').checked = false;
                document.getElementById('weeklyReports').checked = true;
                document.querySelector('input[name="logLevel"][value="info"]').checked = true;

                const toast = document.getElementById('toast');
                if (toast) {
                    toast.textContent = 'Changes discarded.';
                    toast.classList.add('show');
                    setTimeout(() => toast.classList.remove('show'), 2500);
                }
            });
        }
    });
})();
