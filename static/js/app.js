/**
 * SportsBall Core Application Scripts
 * Manages service worker registration, navigation drawer, theme switching,
 * timezone selector, PWA installation prompts, and online/offline connectivity.
 */

document.addEventListener('DOMContentLoaded', () => {
    // 1. Service Worker Registration
    if ('serviceWorker' in navigator) {
        window.addEventListener('load', () => {
            navigator.serviceWorker.register('/sw.js').catch(err => {
                console.log('ServiceWorker registration optional:', err);
            });
        });
    }

    // 2. Sidebar Drawer / Toggle
    const sidebarToggle = document.getElementById('sidebarToggle');
    const sidebarCloseBtn = document.getElementById('sidebarCloseBtn');
    const sidebarBackdrop = document.getElementById('sidebarBackdrop');

    function toggleSidebar() {
        if (window.innerWidth < 992) {
            document.body.classList.toggle('sidebar-open');
        } else {
            document.body.classList.toggle('sidebar-collapsed');
            try {
                localStorage.setItem('sportsball_sidebar_collapsed', document.body.classList.contains('sidebar-collapsed'));
            } catch(e) {}
        }
    }

    function closeMobileSidebar() {
        document.body.classList.remove('sidebar-open');
    }

    if (sidebarToggle) sidebarToggle.addEventListener('click', toggleSidebar);
    if (sidebarCloseBtn) sidebarCloseBtn.addEventListener('click', closeMobileSidebar);
    if (sidebarBackdrop) sidebarBackdrop.addEventListener('click', closeMobileSidebar);

    // Restore desktop collapsed state
    try {
        if (localStorage.getItem('sportsball_sidebar_collapsed') === 'true' && window.innerWidth >= 992) {
            document.body.classList.add('sidebar-collapsed');
        }
    } catch(e) {}

    // 3. Account / Settings & Action Center Dropdowns
    const accountDropdownBtn = document.getElementById('accountDropdownBtn');
    const accountDropdownMenu = document.getElementById('accountDropdownMenu');
    const actionCenterBtn = document.getElementById('actionCenterBtn');
    const actionCenterMenu = document.getElementById('actionCenterMenu');

    function closeDropdown(btn, menu) {
        if (menu) menu.classList.remove('show');
        if (btn) btn.setAttribute('aria-expanded', 'false');
    }

    if (actionCenterBtn && actionCenterMenu) {
        actionCenterBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            closeDropdown(accountDropdownBtn, accountDropdownMenu);
            const isOpen = actionCenterMenu.classList.toggle('show');
            actionCenterBtn.setAttribute('aria-expanded', isOpen);
        });
    }

    if (accountDropdownBtn && accountDropdownMenu) {
        accountDropdownBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            closeDropdown(actionCenterBtn, actionCenterMenu);
            const isOpen = accountDropdownMenu.classList.toggle('show');
            accountDropdownBtn.setAttribute('aria-expanded', isOpen);
        });
    }

    document.addEventListener('click', (e) => {
        if (accountDropdownMenu && accountDropdownBtn && !accountDropdownMenu.contains(e.target) && !accountDropdownBtn.contains(e.target)) {
            closeDropdown(accountDropdownBtn, accountDropdownMenu);
        }
        if (actionCenterMenu && actionCenterBtn && !actionCenterMenu.contains(e.target) && !actionCenterBtn.contains(e.target)) {
            closeDropdown(actionCenterBtn, actionCenterMenu);
        }
    });

    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            if (accountDropdownMenu && accountDropdownMenu.classList.contains('show')) {
                closeDropdown(accountDropdownBtn, accountDropdownMenu);
                accountDropdownBtn.focus();
            }
            if (actionCenterMenu && actionCenterMenu.classList.contains('show')) {
                closeDropdown(actionCenterBtn, actionCenterMenu);
                actionCenterBtn.focus();
            }
        }
    });

    // 4. Theme Switcher (Light / Dark / Auto)
    function applyTheme(theme) {
        document.documentElement.setAttribute('data-theme', theme);
        try {
            localStorage.setItem('sportsball_theme', theme);
        } catch(e) {}
        document.querySelectorAll('.theme-btn').forEach(btn => {
            if (btn.getAttribute('data-theme-val') === theme) {
                btn.classList.add('active');
            } else {
                btn.classList.remove('active');
            }
        });
    }

    const currentTheme = localStorage.getItem('sportsball_theme') || 'system';
    applyTheme(currentTheme);

    document.querySelectorAll('.theme-btn').forEach(btn => {
        btn.addEventListener('click', (e) => {
            e.stopPropagation();
            const theme = btn.getAttribute('data-theme-val');
            applyTheme(theme);
        });
    });

    // 5. Timezone Management
    const timezoneSelect = document.getElementById('userTimezoneSelect');
    const timezonePreview = document.getElementById('timezonePreview');

    function syncTimezoneCookie(tz) {
        const actualTz = (tz === 'auto' || !tz) ? (Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC') : tz;
        document.cookie = 'sportsball_timezone=' + encodeURIComponent(actualTz) + ';path=/;max-age=31536000;SameSite=Lax';
        return actualTz;
    }

    function updateTimezonePreview(tz) {
        if (!timezonePreview) return;
        try {
            const actualTz = (tz === 'auto' || !tz) ? Intl.DateTimeFormat().resolvedOptions().timeZone : tz;
            const nowStr = new Intl.DateTimeFormat('en-US', {
                timeZone: actualTz,
                hour: 'numeric',
                minute: 'numeric',
                second: 'numeric',
                timeZoneName: 'short'
            }).format(new Date());
            timezonePreview.textContent = 'Time: ' + nowStr + ' (' + actualTz + ')';
        } catch(e) {
            timezonePreview.textContent = '';
        }
    }

    const initialTz = localStorage.getItem('sportsball_timezone') || 'auto';
    syncTimezoneCookie(initialTz);

    if (timezoneSelect) {
        timezoneSelect.value = initialTz;
        updateTimezonePreview(initialTz);

        timezoneSelect.addEventListener('change', (e) => {
            const selected = e.target.value;
            try {
                localStorage.setItem('sportsball_timezone', selected);
            } catch(err) {}
            syncTimezoneCookie(selected);
            updateTimezonePreview(selected);
        });
    }

    // 6. PWA Installation Handling (Sidebar Footer + Mobile Banner)
    let deferredInstallPrompt = null;
    const pwaInstallBtn = document.getElementById('pwaInstallBtn');
    const pwaInstallLabel = document.getElementById('pwaInstallLabel');
    const pwaInstallHelp = document.getElementById('pwaInstallHelp');
    const mobilePwaBanner = document.getElementById('mobilePwaBanner');
    const mobilePwaInstallBtn = document.getElementById('mobilePwaInstallBtn');
    const mobilePwaDismissBtn = document.getElementById('mobilePwaDismissBtn');
    const isStandalonePwa = window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;

    if (isStandalonePwa) {
        if (pwaInstallBtn) pwaInstallBtn.style.display = 'none';
        if (mobilePwaBanner) mobilePwaBanner.classList.remove('is-visible');
    } else if (mobilePwaBanner) {
        let dismissed = false;
        try {
            dismissed = localStorage.getItem('sportsball_pwa_banner_dismissed') === '1';
        } catch(err) {}
        if (!dismissed) {
            mobilePwaBanner.classList.add('is-visible');
        }
    }

    if (mobilePwaDismissBtn && mobilePwaBanner) {
        mobilePwaDismissBtn.addEventListener('click', () => {
            mobilePwaBanner.classList.remove('is-visible');
            try {
                localStorage.setItem('sportsball_pwa_banner_dismissed', '1');
            } catch(err) {}
        });
    }

    window.addEventListener('beforeinstallprompt', (e) => {
        e.preventDefault();
        deferredInstallPrompt = e;
        if (pwaInstallLabel) pwaInstallLabel.textContent = '📲 Install SportsBall App';
    });

    async function triggerPwaInstall(e) {
        if (e) e.stopPropagation();
        if (deferredInstallPrompt) {
            deferredInstallPrompt.prompt();
            const { outcome } = await deferredInstallPrompt.userChoice;
            if (outcome === 'accepted') {
                if (pwaInstallBtn) pwaInstallBtn.style.display = 'none';
                if (mobilePwaBanner) mobilePwaBanner.classList.remove('is-visible');
            }
            deferredInstallPrompt = null;
        } else if (isStandalonePwa) {
            alert('SportsBall is already installed on this device.');
        } else {
            const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) && !window.MSStream;
            if (isIOS) {
                if (pwaInstallHelp && pwaInstallBtn && pwaInstallBtn.contains(e?.target)) {
                    pwaInstallHelp.style.display = 'block';
                    pwaInstallHelp.innerHTML = '📲 <strong>To install on iOS</strong>: Tap the <strong>Share</strong> button (square with arrow up) at the bottom of Safari, then choose <strong>"Add to Home Screen"</strong>.';
                } else {
                    alert('To install on iPhone/iPad: Tap the Share button in Safari and choose "Add to Home Screen".');
                }
            } else {
                alert('To install SportsBall: Open your browser menu (three dots) and select "Install App" or "Add to Home screen".');
            }
        }
    }

    if (pwaInstallBtn) {
        pwaInstallBtn.addEventListener('click', triggerPwaInstall);
    }
    if (mobilePwaInstallBtn) {
        mobilePwaInstallBtn.addEventListener('click', triggerPwaInstall);
    }

    // 6b. Global Auth Modals (Sign In & Register) with `next` URL Preservation
    window.openAuthModal = function(modalId, nextUrl) {
        ['authLoginModal', 'authRegisterModal'].forEach(id => {
            const other = document.getElementById(id);
            if (other && other.open && id !== modalId) other.close();
        });
        const errBox = document.getElementById(modalId === 'authLoginModal' ? 'authLoginErrors' : 'authRegisterErrors');
        if (errBox) {
            errBox.style.display = 'none';
            errBox.textContent = '';
        }
        if (nextUrl) {
            const nextInput = document.getElementById(modalId === 'authLoginModal' ? 'authLoginNext' : 'authRegisterNext');
            if (nextInput) nextInput.value = nextUrl;
        }
        const dlg = document.getElementById(modalId);
        if (dlg && typeof dlg.showModal === 'function') {
            dlg.showModal();
        }
    };

    window.closeAuthModal = function(modalId) {
        const dlg = document.getElementById(modalId);
        if (dlg && dlg.open) dlg.close();
    };

    window.fillDevLogin = function(username, password) {
        const uInput = document.getElementById('authLoginUsername');
        const pInput = document.getElementById('authLoginPassword');
        if (uInput) uInput.value = username || '';
        if (pInput) pInput.value = password || '';
        const submitBtn = document.querySelector('#authLoginForm button[type="submit"]');
        if (submitBtn) submitBtn.focus();
    };

    ['authLoginModal', 'authRegisterModal'].forEach(id => {
        const dlg = document.getElementById(id);
        if (dlg) {
            dlg.addEventListener('click', (e) => {
                if (e.target === dlg) dlg.close();
            });
        }
    });

    function bindAjaxAuthForm(formId, errorBoxId) {
        const form = document.getElementById(formId);
        const errorBox = document.getElementById(errorBoxId);
        if (!form) return;

        form.addEventListener('submit', async (e) => {
            e.preventDefault();
            if (errorBox) {
                errorBox.style.display = 'none';
                errorBox.innerHTML = '';
            }
            const submitBtn = form.querySelector('button[type="submit"]');
            if (submitBtn) submitBtn.disabled = true;

            try {
                const resp = await fetch(form.action, {
                    method: 'POST',
                    body: new FormData(form),
                    headers: { 'X-Requested-With': 'XMLHttpRequest' },
                    credentials: 'same-origin',
                });
                const data = await resp.json();
                if (resp.ok && data.ok) {
                    window.location.href = data.redirect_url || window.location.href;
                    return;
                }
                const msgs = Array.isArray(data.errors) && data.errors.length
                    ? data.errors
                    : ['Unable to complete request. Please check your details and try again.'];
                if (errorBox) {
                    errorBox.innerHTML = msgs.map(m => {
                        const div = document.createElement('div');
                        div.textContent = m;
                        return div.outerHTML;
                    }).join('');
                    errorBox.style.display = 'block';
                }
            } catch (err) {
                form.submit();
            } finally {
                if (submitBtn) submitBtn.disabled = false;
            }
        });
    }

    bindAjaxAuthForm('authLoginForm', 'authLoginErrors');
    bindAjaxAuthForm('authRegisterForm', 'authRegisterErrors');

    document.addEventListener('click', (e) => {
        const link = e.target.closest('a[href]');
        if (!link) return;
        if (link.hasAttribute('data-no-modal') || link.target === '_blank' || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
        if (window.location.pathname.startsWith('/users/login') || window.location.pathname.startsWith('/users/register') ||
            window.location.pathname.startsWith('/login') || window.location.pathname.startsWith('/register')) return;

        let parsed;
        try {
            parsed = new URL(link.href, window.location.origin);
        } catch (err) {
            return;
        }
        if (parsed.origin !== window.location.origin) return;

        const isLoginPath = parsed.pathname === '/users/login/' || parsed.pathname === '/login/';
        const isRegisterPath = parsed.pathname === '/users/register/' || parsed.pathname === '/register/';

        if (isLoginPath && document.getElementById('authLoginModal')) {
            e.preventDefault();
            const nextParam = parsed.searchParams.get('next') || (window.location.pathname + window.location.search);
            window.openAuthModal('authLoginModal', nextParam);
        } else if (isRegisterPath && document.getElementById('authRegisterModal') &&
                   !parsed.searchParams.has('invite') && !parsed.searchParams.has('church_invite')) {
            e.preventDefault();
            const nextParam = parsed.searchParams.get('next') || (window.location.pathname + window.location.search);
            window.openAuthModal('authRegisterModal', nextParam);
        }
    });

    // 7. Live Online/Offline Network Status
    const networkStatusDot = document.getElementById('networkStatusDot');
    const networkStatusText = document.getElementById('networkStatusText');

    function updateNetworkStatus() {
        if (!networkStatusDot || !networkStatusText) return;
        if (navigator.onLine) {
            networkStatusDot.className = 'status-dot';
            networkStatusText.textContent = 'Online';
        } else {
            networkStatusDot.className = 'status-dot offline';
            networkStatusText.textContent = 'Offline (Local)';
        }
    }
    window.addEventListener('online', updateNetworkStatus);
    window.addEventListener('offline', updateNetworkStatus);
    updateNetworkStatus();

    initSortableTables();
});

function initSortableTables() {
    document.querySelectorAll('table:not([data-no-sort])').forEach(table => {
        const thead = table.querySelector('thead');
        const tbody = table.querySelector('tbody');
        if (!thead || !tbody) return;

        const headers = Array.from(thead.querySelectorAll('tr:first-child th'));
        headers.forEach((th, colIdx) => {
            const label = th.textContent.trim();
            if (!label || ['action', 'actions'].includes(label.toLowerCase())) return;

            th.classList.add('sortable-th');
            th.style.cursor = 'pointer';
            th.setAttribute('title', 'Click to sort');

            const indicator = document.createElement('span');
            indicator.className = 'sort-indicator';
            indicator.textContent = '⇅';
            th.appendChild(indicator);

            th.addEventListener('click', () => {
                const currentDir = th.getAttribute('data-sort-dir');
                const asc = currentDir !== 'asc';

                headers.forEach(h => {
                    h.removeAttribute('data-sort-dir');
                    const ind = h.querySelector('.sort-indicator');
                    if (ind) ind.textContent = '⇅';
                });

                th.setAttribute('data-sort-dir', asc ? 'asc' : 'desc');
                indicator.textContent = asc ? '▲' : '▼';

                const rows = Array.from(tbody.querySelectorAll('tr'));
                rows.sort((rowA, rowB) => {
                    const cellA = rowA.children[colIdx];
                    const cellB = rowB.children[colIdx];
                    const rawA = (cellA ? cellA.textContent : '').trim();
                    const rawB = (cellB ? cellB.textContent : '').trim();

                    const emptyA = !rawA || rawA === '-' || rawA === '—';
                    const emptyB = !rawB || rawB === '-' || rawB === '—';
                    if (emptyA && emptyB) return 0;
                    if (emptyA) return 1;
                    if (emptyB) return -1;

                    const numMatchA = rawA.replace(/^[#$]/, '').match(/^(-?\d+(?:\.\d+)?)(?:\s*\/|$)/);
                    const numMatchB = rawB.replace(/^[#$]/, '').match(/^(-?\d+(?:\.\d+)?)(?:\s*\/|$)/);
                    if (numMatchA && numMatchB) {
                        const diff = parseFloat(numMatchA[1]) - parseFloat(numMatchB[1]);
                        return asc ? diff : -diff;
                    }

                    const cmp = rawA.localeCompare(rawB, undefined, { numeric: true, sensitivity: 'base' });
                    return asc ? cmp : -cmp;
                });

                rows.forEach(r => tbody.appendChild(r));
            });
        });
    });
}
