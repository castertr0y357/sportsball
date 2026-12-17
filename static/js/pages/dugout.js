/**
 * Dugout Scoring Console - Interactive Single Page Scoring Engine
 * Manages baseball/softball diamond animation, runner drag/drop, pitch counts,
 * court game clocks, audio walk-up fanfare synthesizer, and offline sync queue.
 */
let walkupTimer = null;
let wakeLock = null;

// Screen Wake Lock API
async function requestScreenWakeLock() {
    if ('wakeLock' in navigator) {
        try {
            wakeLock = await navigator.wakeLock.request('screen');
            const badge = document.getElementById('wake-lock-badge');
            if (badge) badge.style.display = 'inline-flex';
            wakeLock.addEventListener('release', () => {
                if (badge) badge.style.display = 'none';
            });
        } catch (err) {}
    }
}
document.addEventListener('visibilitychange', async () => {
    if (wakeLock !== null && document.visibilityState === 'visible') {
        await requestScreenWakeLock();
    }
});
requestScreenWakeLock();

// Console Mode (Simple vs Detailed)
function setConsoleMode(mode) {
    localStorage.setItem(MODE_STORAGE_KEY, mode);
    const simpleSec = document.getElementById('simple-mode-section');
    const detailedSec = document.getElementById('detailed-mode-section');
    const countWrap = document.getElementById('count-tracker-wrap');
    const modeLabel = document.getElementById('mode-toggle-kebab-label');

    if (mode === 'simple') {
        if (simpleSec) simpleSec.style.display = 'block';
        if (detailedSec) detailedSec.style.display = 'none';
        if (countWrap) countWrap.style.display = 'none';
        if (modeLabel) modeLabel.textContent = '🔬 Switch to Detailed Mode';
    } else {
        if (simpleSec) simpleSec.style.display = 'none';
        if (detailedSec) detailedSec.style.display = 'block';
        if (countWrap && gameState.is_diamond_sport) countWrap.style.display = 'inline-block';
        if (modeLabel) modeLabel.textContent = '⚡ Switch to Simple Mode';
    }
}

function toggleConsoleMode() {
    const current = localStorage.getItem(MODE_STORAGE_KEY) || 'detailed';
    setConsoleMode(current === 'simple' ? 'detailed' : 'simple');
}

// Flyout Drawers & Kebabs
function closeDugoutKebabs() {
    document.querySelectorAll('details.dugout-kebab[open]').forEach(d => d.removeAttribute('open'));
}

function closeDugoutDrawers() {
    document.querySelectorAll('.dugout-flyout-drawer.open').forEach(el => el.classList.remove('open'));
    const backdrop = document.getElementById('drawerBackdrop');
    if (backdrop) backdrop.classList.remove('open');
}

function openDugoutDrawer(drawerId) {
    closeDugoutKebabs();
    const target = document.getElementById(drawerId);
    if (!target) return;
    const wasOpen = target.classList.contains('open');
    closeDugoutDrawers();
    if (wasOpen) return;

    target.classList.add('open');
    const backdrop = document.getElementById('drawerBackdrop');
    if (backdrop) backdrop.classList.add('open');
    if (drawerId === 'soundboardDrawer' && window.DugoutSoundboard && window.DugoutSoundboard.syncDrawerState) {
        window.DugoutSoundboard.syncDrawerState();
    }
}

function switchRosterTab(side) {
    const awayBtn = document.getElementById('tab-roster-away');
    const homeBtn = document.getElementById('tab-roster-home');
    const awayPanel = document.getElementById('roster-panel-away');
    const homePanel = document.getElementById('roster-panel-home');
    const showHome = side === 'home';

    if (awayBtn) awayBtn.classList.toggle('active', !showHome);
    if (homeBtn) homeBtn.classList.toggle('active', showHome);
    if (awayPanel) awayPanel.style.display = showHome ? 'none' : 'block';
    if (homePanel) homePanel.style.display = showHome ? 'block' : 'none';
}

function getDynamicPeriodActionLabel(state) {
    if (state.is_diamond_sport !== false) return 'Next Half-Inning';
    const sport = (state.sport || '').toLowerCase();
    if (sport === 'basketball') return 'Next Quarter';
    if (sport === 'volleyball') return 'Next Set';
    if (sport === 'soccer' || sport === 'flag_football') return 'Next Half';
    return `Next ${state.period_label || 'Period'}`;
}

function getFlagDownOrdinal(downVal) {
    return { 1: '1st', 2: '2nd', 3: '3rd', 4: '4th' }[downVal] || `${downVal}th`;
}

let flagClockBaseSec = 1200;
let flagClockBaseTs = Date.now();
let flagClockRunning = false;

function formatClockMmSs(totalSec) {
    const s = Math.max(0, Math.floor(totalSec));
    const mins = Math.floor(s / 60);
    const rem = s % 60;
    return `${mins}:${rem < 10 ? '0' : ''}${rem}`;
}

function updateFlagClockPillUI() {
    const pill = document.getElementById('flag-game-clock-pill');
    if (!pill || !gameState) return;
    if (gameState.sport !== 'flag_football' && gameState.sport !== 'soccer') {
        pill.style.display = 'none';
        return;
    }
    pill.style.display = 'inline-flex';
    pill.style.cursor = gameState.sport === 'soccer' ? 'pointer' : 'default';
    const elapsed = flagClockRunning ? Math.floor((Date.now() - flagClockBaseTs) / 1000) : 0;
    const rem = Math.max(0, flagClockBaseSec - elapsed);
    pill.textContent = `⏱️ ${formatClockMmSs(rem)}`;
    pill.style.color = (gameState.sport === 'flag_football' && rem <= 120) ? '#fca5a5' : '#fde68a';
}

function getLiveClockRemaining() {
    const elapsed = flagClockRunning ? Math.floor((Date.now() - flagClockBaseTs) / 1000) : 0;
    return Math.max(0, flagClockBaseSec - elapsed);
}

function toggleSoccerClock() {
    const rem = getLiveClockRemaining();
    sendAction('clock_update', { remaining: rem, running: !flagClockRunning });
}

function resetSoccerClock() {
    const defaultMins = (gameState && gameState.default_period_minutes) ? Number(gameState.default_period_minutes) : 30;
    sendAction('clock_update', { remaining: defaultMins * 60, running: false });
}

function handleConsoleClockClick() {
    if (!gameState || gameState.sport !== 'soccer') return;
    const rem = getLiveClockRemaining();
    const raw = window.prompt('Set Soccer Clock (MM:SS or total seconds):', formatClockMmSs(rem));
    if (raw === null) return;
    const trimmed = raw.trim();
    let nextSec = null;
    if (trimmed.includes(':')) {
        const parts = trimmed.split(':');
        const m = parseInt(parts[0], 10);
        const s = parseInt(parts[1] || '0', 10);
        if (!Number.isNaN(m) && !Number.isNaN(s)) {
            nextSec = Math.max(0, m * 60 + Math.max(0, Math.min(59, s)));
        }
    } else {
        const s = parseInt(trimmed, 10);
        if (!Number.isNaN(s)) nextSec = Math.max(0, s);
    }
    if (nextSec !== null) {
        sendAction('clock_update', { remaining: nextSec, running: flagClockRunning });
    }
}

function renderFlagFieldStrip(state) {
    const fieldLen = Number(state.flag_field_length || 60);
    const yardline = Math.max(1, Math.min(fieldLen - 1, Number(state.flag_yardline || (fieldLen <= 50 ? 5 : 10))));
    const downNum = Number(state.flag_down || 1);
    const isAwayPoss = (state.inning_half !== 'bottom');
    const physicalYard = isAwayPoss ? yardline : (fieldLen - yardline);
    const pct = Math.max(4, Math.min(96, (physicalYard / fieldLen) * 100));

    const lenLabel = document.getElementById('flag-field-len-label');
    if (lenLabel) lenLabel.textContent = fieldLen;

    const readout = document.getElementById('flag-down-readout');
    if (readout) {
        const ydText = state.flag_yardline_label || (yardline === Math.floor(fieldLen / 2) ? `Midfield (${yardline})` : (yardline < fieldLen / 2 ? `Own ${yardline}` : `Opp ${fieldLen - yardline}`));
        readout.textContent = `${getFlagDownOrdinal(downNum)} Down • ${ydText}`;
    }

    const patBadge = document.getElementById('flag-pat-badge');
    if (patBadge) patBadge.style.display = state.flag_pat_pending ? 'inline-block' : 'none';

    const ballMarker = document.getElementById('flag-ball-marker');
    if (ballMarker) {
        ballMarker.style.left = `${pct.toFixed(1)}%`;
        const shortYd = yardline <= Math.floor(fieldLen / 2) ? yardline : (fieldLen - yardline);
        ballMarker.textContent = isAwayPoss ? `🏈 ${shortYd} ▶` : `◀ 🏈 ${shortYd}`;
    }

    const markersEl = document.getElementById('flag-yard-markers');
    if (markersEl) {
        const q1 = Math.floor(fieldLen / 4);
        const mid = Math.floor(fieldLen / 2);
        const q3 = Math.floor((3 * fieldLen) / 4);
        const ticks = [
            { y: q1, lbl: `${q1}`, isMid: false },
            { y: mid, lbl: `MID (${mid})`, isMid: true },
            { y: q3, lbl: `${fieldLen - q3}`, isMid: false },
        ];
        markersEl.innerHTML = ticks.map(t => {
            const leftPct = ((t.y / fieldLen) * 100).toFixed(2);
            return `<div class="flag-yard-line${t.isMid ? ' is-midfield' : ''}" style="left:${leftPct}%;"><span class="flag-yard-label">${t.lbl}</span></div>`;
        }).join('');
    }
}

function handleFlagFieldClick(evt) {
    const playfield = document.getElementById('flag-playfield');
    if (!playfield || !gameState) return;
    const rect = playfield.getBoundingClientRect();
    if (!rect.width) return;
    const ratio = Math.max(0, Math.min(1, (evt.clientX - rect.left) / rect.width));
    const fieldLen = Number(gameState.flag_field_length || 60);
    const physicalSnapped = Math.round((ratio * fieldLen) / 5) * 5;
    const isAwayPoss = (gameState.inning_half !== 'bottom');
    let offensiveYard = isAwayPoss ? physicalSnapped : (fieldLen - physicalSnapped);
    offensiveYard = Math.max(1, Math.min(fieldLen - 1, offensiveYard));
    sendAction('flag_set_yardline', { yardline: offensiveYard });
}

async function shareGameLink() {
    const isFinal = (gameState.status === 'completed' || gameState.status === 'disputed');
    const path = isFinal ? BOX_SCORE_URL : GAMECAST_URL;
    const fullUrl = new URL(path, window.location.origin).toString();
    const shareTitle = `${document.getElementById('team2-name')?.textContent || 'Away'} vs ${document.getElementById('team1-name')?.textContent || 'Home'}`;
    const labelEl = document.getElementById('btn-dynamic-share-label');
    const originalText = isFinal ? 'Share Box Score' : 'Share Public GameCast';

    if (navigator.share) {
        try {
            await navigator.share({ title: shareTitle, url: fullUrl });
            return;
        } catch (err) {}
    }

    try {
        await navigator.clipboard.writeText(fullUrl);
        if (labelEl) {
            labelEl.textContent = '✓ Link Copied!';
            setTimeout(() => { labelEl.textContent = originalText; }, 2200);
        }
    } catch (err) {
        window.prompt('Copy shareable link:', fullUrl);
    }
}

document.addEventListener('click', (e) => {
    document.querySelectorAll('details.dugout-kebab[open]').forEach(menu => {
        if (!menu.contains(e.target)) menu.removeAttribute('open');
    });
});

// Bleacher Sun Mode
function toggleBleacherMode() {
    document.body.classList.toggle('bleacher-mode');
}

function getActiveBattingLineup() {
    if (!gameState) return [];
    if (gameState.inning_half) {
        return gameState.inning_half === 'top' ? (gameState.team2_lineup || []) : (gameState.team1_lineup || []);
    }
    return gameState.batting_team_name === gameState.team2_name
        ? (gameState.team2_lineup || [])
        : (gameState.team1_lineup || []);
}

function formatRunnerTag(runner) {
    if (!runner) return '';
    if (runner.jersey !== null && runner.jersey !== undefined && runner.jersey !== '') {
        return `#${runner.jersey}`;
    }
    return (runner.name || '').split(' ').slice(-1)[0] || '';
}

function formatRunnerFull(runner, fallbackLabel) {
    if (!runner) return fallbackLabel;
    const j = (runner.jersey !== null && runner.jersey !== undefined && runner.jersey !== '') ? `#${runner.jersey} ` : '';
    return `${j}${runner.name}`;
}

// Runner Base Modal
let selectedBase = null;
let shortcutDesignatedRunnerId = null;
let shortcutLastOutRunnerId = null;

function handleBaseClick(base) {
    selectedBase = base;
    shortcutDesignatedRunnerId = null;
    shortcutLastOutRunnerId = null;

    const isOccupied = (base === '1B' && gameState.runner_on_first) ||
                       (base === '2B' && gameState.runner_on_second) ||
                       (base === '3B' && gameState.runner_on_third);
    const runnerObj = (gameState.runners && gameState.runners[base]) ? gameState.runners[base] : null;
    const labelEl = document.getElementById('runnerBaseLabel');
    const occDiv = document.getElementById('runnerOccupiedActions');
    const emptyDiv = document.getElementById('runnerEmptyActions');
    const lineup = getActiveBattingLineup().filter(p => p.player_id && p.is_present);

    if (!isOccupied) {
        if (labelEl) labelEl.textContent = `Empty Base (${base})`;
        if (occDiv) occDiv.style.display = 'none';
        if (emptyDiv) emptyDiv.style.display = 'grid';
        const emptyName = document.getElementById('runnerEmptyBaseName');
        if (emptyName) emptyName.textContent = base;
        const placeSel = document.getElementById('runnerPlaceSelect');
        if (placeSel) {
            placeSel.innerHTML = '<option value="">-- Place Generic Runner --</option>' +
                lineup.map(p => `<option value="${p.player_id}">${p.jersey !== null && p.jersey !== '-' ? '#' + p.jersey + ' ' : ''}${p.name}</option>`).join('');
        }
    } else {
        if (labelEl) labelEl.textContent = runnerObj ? `${base} — ${formatRunnerFull(runnerObj, '')}` : `Runner on ${base}`;
        if (occDiv) occDiv.style.display = 'grid';
        if (emptyDiv) emptyDiv.style.display = 'none';

        const advBtn = document.getElementById('btn-advance-base');
        if (advBtn) {
            if (base === '1B') advBtn.textContent = 'Advance to 2nd Base →';
            else if (base === '2B') advBtn.textContent = 'Advance to 3rd Base →';
            else if (base === '3B') advBtn.textContent = 'Advance Home (+1 Run) →';
        }
        const btnThird = document.getElementById('btn-advance-third');
        if (btnThird) {
            btnThird.style.display = base === '1B' ? 'block' : 'none';
        }

        const btnDes = document.getElementById('btn-swap-designated');
        if (btnDes) {
            const entry = runnerObj ? lineup.find(p => p.player_id === runnerObj.id && p.courtesy_runner_id) : null;
            if (entry) {
                shortcutDesignatedRunnerId = entry.courtesy_runner_id;
                const cj = (entry.courtesy_runner_jersey !== null && entry.courtesy_runner_jersey !== undefined) ? `#${entry.courtesy_runner_jersey} ` : '';
                btnDes.textContent = `★ Designated Runner: ${cj}${entry.courtesy_runner_name}`;
                btnDes.style.display = 'block';
            } else {
                btnDes.style.display = 'none';
            }
        }

        const btnLastOut = document.getElementById('btn-swap-last-out');
        if (btnLastOut) {
            const lo = gameState.last_out;
            if (lo && (!runnerObj || lo.id !== runnerObj.id)) {
                shortcutLastOutRunnerId = lo.id;
                btnLastOut.textContent = `↩ Use Last Out: ${formatRunnerFull(lo, '')}`;
                btnLastOut.style.display = 'block';
            } else {
                btnLastOut.style.display = 'none';
            }
        }

        const swapSel = document.getElementById('runnerSwapSelect');
        if (swapSel) {
            const candidates = lineup.filter(p => !runnerObj || p.player_id !== runnerObj.id);
            swapSel.innerHTML = '<option value="">-- Choose Teammate --</option>' +
                candidates.map(p => `<option value="${p.player_id}">${p.jersey !== null && p.jersey !== '-' ? '#' + p.jersey + ' ' : ''}${p.name}</option>`).join('');
        }
    }
    document.getElementById('runnerModal').style.display = 'flex';
}
function closeRunnerModal() {
    document.getElementById('runnerModal').style.display = 'none';
    selectedBase = null;
}
function executeRunnerAction(act) {
    if (!selectedBase) return;
    const base = selectedBase;
    closeRunnerModal();
    if (act === 'advance') {
        const to = base === '1B' ? '2B' : (base === '2B' ? '3B' : 'home');
        sendAction('advance_runner', {from_base: base, to_base: to});
    } else if (act === 'advance_third') {
        sendAction('advance_runner', {from_base: '1B', to_base: '3B'});
    } else if (act === 'score') {
        sendAction('advance_runner', {from_base: base, to_base: 'home'});
    } else if (act === 'out') {
        sendAction('advance_runner', {from_base: base, to_base: 'out'});
    } else if (act === 'toggle') {
        sendAction('toggle_base', {base: base});
    }
}
function swapWithShortcut(kind) {
    if (!selectedBase) return;
    const runnerId = kind === 'designated' ? shortcutDesignatedRunnerId : shortcutLastOutRunnerId;
    if (!runnerId) return;
    const base = selectedBase;
    closeRunnerModal();
    sendAction('swap_runner', {base, runner_id: runnerId});
}
function executeSwapRunner() {
    if (!selectedBase) return;
    const sel = document.getElementById('runnerSwapSelect');
    const runnerId = sel ? sel.value : '';
    if (!runnerId) return;
    const base = selectedBase;
    closeRunnerModal();
    sendAction('swap_runner', {base, runner_id: runnerId});
}
function executePlaceRunner() {
    if (!selectedBase) return;
    const sel = document.getElementById('runnerPlaceSelect');
    const runnerId = sel ? (sel.value || null) : null;
    const base = selectedBase;
    closeRunnerModal();
    sendAction('place_runner', {base, runner_id: runnerId});
}

// Auto Courtesy Runner Prompt Modal
let pendingCourtesyPrompt = null;
function openCourtesyPromptModal(promptData) {
    pendingCourtesyPrompt = promptData;
    const textEl = document.getElementById('courtesyPromptText');
    if (textEl) {
        const bj = (promptData.batter_jersey !== null && promptData.batter_jersey !== undefined) ? `#${promptData.batter_jersey} ` : '';
        const rj = (promptData.runner_jersey !== null && promptData.runner_jersey !== undefined) ? `#${promptData.runner_jersey} ` : '';
        textEl.innerHTML = `<strong>${bj}${promptData.batter_name}</strong> reached <strong>${promptData.base}</strong>. Send in designated courtesy runner <strong>${rj}${promptData.runner_name}</strong>?`;
    }
    const modal = document.getElementById('courtesyPromptModal');
    if (modal) modal.style.display = 'flex';
}
function closeCourtesyPrompt() {
    pendingCourtesyPrompt = null;
    const modal = document.getElementById('courtesyPromptModal');
    if (modal) modal.style.display = 'none';
}
function confirmCourtesyPrompt() {
    if (!pendingCourtesyPrompt) return;
    const { base, runner_id } = pendingCourtesyPrompt;
    closeCourtesyPrompt();
    sendAction('swap_runner', { base, runner_id });
}

// Inline Protest Modal (stays at Dugout Console)
function openProtestModal() {
    const modal = document.getElementById('protestModal');
    if (modal) modal.style.display = 'flex';
}
function closeProtestModal() {
    const modal = document.getElementById('protestModal');
    if (modal) modal.style.display = 'none';
}
function openDisputeModal() { openProtestModal(); }
function closeDisputeModal() { closeProtestModal(); }

// Multi-Out Modal (Double / Triple Play with Base Removal)
function openMultiOutModal() {
    const container = document.getElementById('multiOutChoices');
    if (!container) return;

    const batterLabel = (gameState.current_batter && gameState.current_batter.name)
        ? `Batter: ${gameState.current_batter.name}`
        : 'Current Batter';

    const runners = gameState.runners || {};
    const options = [{ key: 'batter', label: batterLabel, checked: true }];
    let precheckedRunner = false;
    [
        ['1B', !!gameState.runner_on_first, runners['1B'] ? `1B: ${formatRunnerFull(runners['1B'], '')}` : 'Runner on 1B'],
        ['2B', !!gameState.runner_on_second, runners['2B'] ? `2B: ${formatRunnerFull(runners['2B'], '')}` : 'Runner on 2B'],
        ['3B', !!gameState.runner_on_third, runners['3B'] ? `3B: ${formatRunnerFull(runners['3B'], '')}` : 'Runner on 3B'],
    ].forEach(([key, occupied, label]) => {
        if (occupied) {
            const shouldCheck = !precheckedRunner;
            precheckedRunner = true;
            options.push({ key, label, checked: shouldCheck });
        }
    });

    container.innerHTML = options.map(opt => `
        <label style="display:flex; align-items:center; gap:0.6rem; padding:0.6rem 0.75rem; background:var(--surface-alt); border:1px solid var(--border); border-radius:8px; cursor:pointer; font-weight:600; font-size:0.92rem; margin:0;">
            <input type="checkbox" class="multi-out-target" value="${opt.key}" ${opt.checked ? 'checked' : ''} onchange="updateMultiOutSummary()" style="width:auto;">
            <span>${opt.label}</span>
        </label>
    `).join('');

    const safeChk = document.getElementById('multiOutBatterSafe');
    if (safeChk) safeChk.checked = true;
    updateMultiOutSummary();

    const modal = document.getElementById('multiOutModal');
    if (modal) modal.style.display = 'flex';
}

function closeMultiOutModal() {
    const modal = document.getElementById('multiOutModal');
    if (modal) modal.style.display = 'none';
}

function updateMultiOutSummary() {
    const checked = Array.from(document.querySelectorAll('#multiOutChoices .multi-out-target:checked')).map(el => el.value);
    const batterOut = checked.includes('batter');
    const safeWrap = document.getElementById('multiOutBatterSafeWrap');
    if (safeWrap) safeWrap.style.display = batterOut ? 'none' : 'block';

    const btn = document.getElementById('btnConfirmMultiOut');
    if (!btn) return;
    const count = checked.length;
    if (count < 2) {
        btn.disabled = true;
        btn.textContent = 'Select at least 2 outs';
    } else if (count >= 3) {
        btn.disabled = false;
        btn.textContent = `Record ${count} Outs (TP)`;
    } else {
        btn.disabled = false;
        btn.textContent = 'Record 2 Outs (DP)';
    }
}

function submitMultiOut() {
    const outTargets = Array.from(document.querySelectorAll('#multiOutChoices .multi-out-target:checked')).map(el => el.value);
    if (outTargets.length < 2) return;
    const safeChk = document.getElementById('multiOutBatterSafe');
    const batterSafe = !outTargets.includes('batter') && !!(safeChk && safeChk.checked);
    closeMultiOutModal();
    sendAction('multi_out', {
        out_targets: outTargets,
        batter_safe_at_first: batterSafe,
    });
}

// Forfeit Modal
function openForfeitModal() {
    document.getElementById('forfeitModal').style.display = 'flex';
}
function closeForfeitModal() {
    document.getElementById('forfeitModal').style.display = 'none';
}
function submitForfeit() {
    const winnerId = document.getElementById('forfeitWinnerSelect').value;
    const reason = document.getElementById('forfeitReasonInput').value.trim();
    if (!confirm('Confirm recording an official forfeit? This will mark the game completed.')) return;
    closeForfeitModal();
    sendAction('record_forfeit', {winner_id: winnerId, notes: reason});
}

function handleHomerunClick() {
    const limit = gameState ? gameState.home_run_limit_per_game : null;
    if (limit !== null && limit !== undefined) {
        const isBottom = gameState.inning_half === 'bottom';
        const used = isBottom ? (gameState.team1_over_fence_hrs || 0) : (gameState.team2_over_fence_hrs || 0);
        const statusEl = document.getElementById('hrTypeLimitStatus');
        const overBtn = document.getElementById('btn-hr-over-fence');
        if (statusEl) {
            statusEl.textContent = used >= limit
                ? `Over-the-fence HR limit reached (${used}/${limit}). Another over-the-fence HR will be recorded as an automatic out.`
                : `Over-the-fence HRs used by batting team: ${used} of ${limit}.`;
        }
        if (overBtn) {
            overBtn.textContent = used >= limit
                ? `Over-the-Fence HR (${used}/${limit} — Automatic Out)`
                : `Over-the-Fence HR (${used}/${limit} used)`;
        }
        const modal = document.getElementById('hrTypeModal');
        if (modal) {
            modal.style.display = 'flex';
            return;
        }
    }
    sendAction('homerun');
}
function closeHrTypeModal() {
    const modal = document.getElementById('hrTypeModal');
    if (modal) modal.style.display = 'none';
}
function submitHomerunType(insideThePark) {
    closeHrTypeModal();
    sendAction('homerun', {inside_the_park: !!insideThePark});
}

// Offline Queue Management
function getOfflineQueue() {
    try {
        const raw = localStorage.getItem(QUEUE_STORAGE_KEY);
        return raw ? JSON.parse(raw) : [];
    } catch (e) {
        return [];
    }
}

function pushOfflineQueue(actionItem) {
    const queue = getOfflineQueue();
    queue.push(actionItem);
    try {
        localStorage.setItem(QUEUE_STORAGE_KEY, JSON.stringify(queue));
    } catch (e) {}
    updateQueueIndicator();
}

function clearOfflineQueue() {
    localStorage.removeItem(QUEUE_STORAGE_KEY);
    updateQueueIndicator();
}

function updateQueueIndicator() {
    const queue = getOfflineQueue();
    const banner = document.getElementById('offline-sync-banner');
    const qInd = document.getElementById('queue-indicator');
    const syncBtn = document.getElementById('btn-sync-now');
    if (queue.length > 0) {
        if (banner) banner.style.display = 'flex';
        if (qInd) {
            qInd.style.display = 'inline-block';
            qInd.textContent = `${queue.length} action${queue.length === 1 ? '' : 's'} pending sync`;
        }
        if (syncBtn) syncBtn.style.display = 'inline-block';
    } else {
        if (banner) banner.style.display = 'none';
        if (qInd) qInd.style.display = 'none';
        if (syncBtn) syncBtn.style.display = 'none';
    }
}

function updateConnectionBadge() {
    const connInd = document.getElementById('conn-indicator');
    if (!connInd) return;
    if (navigator.onLine) {
        connInd.className = 'dugout-status-pill dugout-pill-online badge-success';
        connInd.textContent = '● Online';
        flushOfflineQueue();
    } else {
        connInd.className = 'dugout-status-pill dugout-pill-offline badge-warning';
        connInd.textContent = '○ Offline';
    }
}

window.addEventListener('online', updateConnectionBadge);
window.addEventListener('offline', updateConnectionBadge);

async function precacheGameForOffline() {
    const cacheBtn = document.getElementById('btn-precache');
    const cacheInd = document.getElementById('cache-indicator');
    cacheBtn.disabled = true;
    cacheInd.textContent = 'Caching walk-up songs...';

    const urlsToCache = [];
    if (window.caches) {
        try {
            const cache = await caches.open('csl-audio-v1');
            let cachedCount = 0;

            if (gameState.current_batter && gameState.current_batter.walkup_song_url) {
                urlsToCache.push(gameState.current_batter.walkup_song_url);
            }
            if (gameState.on_deck_batter && gameState.on_deck_batter.walkup_song_url) {
                urlsToCache.push(gameState.on_deck_batter.walkup_song_url);
            }

            for (const url of urlsToCache) {
                if (url) {
                    try {
                        const res = await fetch(url);
                        if (res.ok) {
                            await cache.put(url, res);
                            cachedCount++;
                        }
                    } catch (err) {}
                }
            }

            cacheInd.className = 'badge badge-success';
            cacheInd.textContent = `✓ Offline Ready (${cachedCount} songs cached)`;
            cacheBtn.textContent = '✓ Audio Cached';
        } catch (e) {
            cacheInd.textContent = 'Cache complete';
        }
    } else {
        cacheInd.textContent = 'Browser caching active';
    }
    cacheBtn.disabled = false;
}

function stopWalkupAudio() {
    const audio = document.getElementById('dugout-walkup-audio');
    if (walkupTimer) clearTimeout(walkupTimer);
    if (audio) {
        audio.pause();
        audio.volume = 1.0;
    }
}

function playCurrentWalkup() {
    const batter = gameState.current_batter;
    if (!batter || !batter.walkup_song_url) return;
    const audio = document.getElementById('dugout-walkup-audio');
    stopWalkupAudio();

    audio.src = batter.walkup_song_url;
    const startSec = parseFloat(batter.walkup_start_seconds) || 0;
    const durationSec = parseFloat(batter.walkup_duration_seconds) || 12;

    audio.onloadedmetadata = () => {
        audio.currentTime = Math.min(startSec, Math.max(0, audio.duration - 1));
        audio.volume = 1.0;
        audio.play().catch(() => {});
    };
    audio.load();

    walkupTimer = setTimeout(() => {
        stopWalkupAudio();
    }, durationSec * 1000);
}

function playTeamIntro(whichTeam) {
    const intro = whichTeam === 'team1' ? gameState.team1_intro : gameState.team2_intro;
    if (!intro || !intro.url) return;
    const audio = document.getElementById('dugout-walkup-audio');
    stopWalkupAudio();

    audio.src = intro.url;
    const startSec = parseFloat(intro.start) || 0;
    const durationSec = parseFloat(intro.duration) || 15;

    audio.onloadedmetadata = () => {
        audio.currentTime = Math.min(startSec, Math.max(0, audio.duration - 1));
        audio.volume = 1.0;
        audio.play().catch(() => {});
    };
    audio.load();

    walkupTimer = setTimeout(() => {
        stopWalkupAudio();
    }, durationSec * 1000);
}

// Quick Substitutions
let currentSubOutEntryId = null;
let currentSubContainerId = null;

function openSubModal(outEntryId, outPlayerName, containerId) {
    currentSubOutEntryId = outEntryId;
    currentSubContainerId = containerId;
    document.getElementById('subOutPlayerName').textContent = outPlayerName;

    const select = document.getElementById('subIncomingSelect');
    select.innerHTML = '';

    const isTeam1 = containerId.includes('team1');
    const lineup = isTeam1 ? (gameState.team1_lineup || []) : (gameState.team2_lineup || []);
    const bench = lineup.filter(p => !p.is_present);

    if (!bench.length) {
        select.innerHTML = '<option value="">-- No bench players available --</option>';
    } else {
        bench.forEach(p => {
            const opt = document.createElement('option');
            opt.value = p.entry_id;
            opt.textContent = `${p.name} ${p.jersey ? '#' + p.jersey : ''}`;
            select.appendChild(opt);
        });
    }

    document.getElementById('subModal').style.display = 'flex';
}

function closeSubModal() {
    document.getElementById('subModal').style.display = 'none';
}

function confirmSub() {
    const inEntryId = document.getElementById('subIncomingSelect').value;
    if (!inEntryId) {
        alert("Please select a bench player to substitute in.");
        return;
    }
    closeSubModal();
    sendAction('substitute_player', {
        out_entry_id: currentSubOutEntryId,
        in_entry_id: inEntryId
    });
}

function renderLineup(containerId, lineup, currentBatterId) {
    const container = document.getElementById(containerId);
    if (!lineup || !lineup.length) {
        container.innerHTML = '<p style="color:var(--text-muted);">No players on roster.</p>';
        return;
    }
    const presentPool = lineup.filter(p => p.player_id && p.is_present);
    container.innerHTML = lineup.map((item, idx) => {
        const isAtBat = currentBatterId && item.player_id === currentBatterId;
        const rowClass = `lineup-row ${!item.is_present ? 'absent' : ''} ${isAtBat ? 'at-bat' : ''}`;
        const jersey = item.jersey !== null && item.jersey !== undefined ? `#${item.jersey}` : '';
        const songBadge = item.walkup_title
            ? `<span class="badge badge-primary" title="${item.walkup_title}">&#9835; ${item.walkup_title}</span>`
            : '';
        const crOptions = presentPool
            .filter(p => p.player_id !== item.player_id)
            .map(p => `<option value="${p.player_id}" ${item.courtesy_runner_id === p.player_id ? 'selected' : ''}>CR: ${p.jersey !== null && p.jersey !== '-' ? '#' + p.jersey + ' ' : ''}${p.name}</option>`)
            .join('');
        const crSelect = item.player_id
            ? `<select onchange="sendAction('set_courtesy_runner', {entry_id: ${item.entry_id}, runner_id: this.value || null})" title="Designated Courtesy Runner" style="font-size:0.72rem; padding:0.15rem 0.3rem; max-width:110px; border-radius:4px; border:1px solid var(--border); background:var(--surface); color:var(--text); margin:0;"><option value="">No CR</option>${crOptions}</select>`
            : '';
        return `
            <div class="${rowClass}">
                <div style="display:flex; align-items:center; gap:0.5rem; flex-wrap:wrap;">
                    <input type="checkbox" ${item.is_present ? 'checked' : ''}
                           onchange="sendAction('toggle_attendance', {entry_id: ${item.entry_id}})"
                           title="Toggle Game-Day Attendance" style="width:auto;">
                    <span><strong>${idx + 1}.</strong> ${item.name} ${jersey}</span>
                    ${songBadge}
                </div>
                <div style="display:flex; gap:0.25rem; align-items:center; flex-wrap:wrap; justify-content:flex-end;">
                    ${crSelect}
                    <button type="button" class="btn btn-sm btn-secondary" style="font-size:0.75rem; padding:0.2rem 0.45rem;" onclick="openSubModal(${item.entry_id}, '${item.name.replace(/'/g, "\\'")}', '${containerId}')" title="Substitute Player">Sub</button>
                    <button type="button" class="btn btn-sm btn-secondary" onclick="sendAction('move_lineup', {entry_id: ${item.entry_id}, direction: 'up'})">&uarr;</button>
                    <button type="button" class="btn btn-sm btn-secondary" onclick="sendAction('move_lineup', {entry_id: ${item.entry_id}, direction: 'down'})">&darr;</button>
                </div>
            </div>
        `;
    }).join('');
}

let atBatResolved = false;
let errorEligibleOnCurrentPlay = false;

function resolveOutcomeTracking(action, prevState, nextState) {
    const halfChanged = prevState && (
        prevState.inning_half !== nextState.inning_half ||
        prevState.current_inning !== nextState.current_inning
    );
    if (halfChanged || action === 'next_batter' || action === 'flip_half' || action === 'undo') {
        atBatResolved = false;
        errorEligibleOnCurrentPlay = false;
        return;
    }
    if (['single', 'double', 'triple', 'homerun', 'walk', 'out', 'double_play', 'multi_out', 'reached_on_error'].includes(action)) {
        atBatResolved = true;
        if (['single', 'double', 'triple'].includes(action)) {
            errorEligibleOnCurrentPlay = true;
        } else if (action !== 'reached_on_error') {
            errorEligibleOnCurrentPlay = false;
        }
        return;
    }
    errorEligibleOnCurrentPlay = false;
    if (action === 'count_ball' && prevState && (prevState.balls || 0) >= 3 && (nextState.balls || 0) < (prevState.balls || 0)) {
        atBatResolved = true;
        return;
    }
    if ((action === 'count_strike' || action === 'count_foul') && prevState && (nextState.outs || 0) > (prevState.outs || 0)) {
        atBatResolved = true;
    }
}

function renderState(state) {
    gameState = state;
    try {
        localStorage.setItem(STATE_STORAGE_KEY, JSON.stringify(state));
    } catch (e) {}

    document.getElementById('team1-score').textContent = state.team1_score;
    document.getElementById('team2-score').textContent = state.team2_score;
    document.getElementById('team1-hits').textContent = state.team1_hits;
    document.getElementById('team2-hits').textContent = state.team2_hits;

    const isDiamond = state.is_diamond_sport !== undefined ? state.is_diamond_sport : true;
    const scoreLabel = state.score_label || 'Points';
    const periodLabel = state.period_label || 'Period';
    const isBasketball = (state.sport === 'basketball');
    const isFlag = (state.sport === 'flag_football');
    const isSoccer = (state.sport === 'soccer');
    const isVolleyball = (state.sport === 'volleyball');
    const isPickleball = (state.sport === 'pickleball');
    const isCornhole = (state.sport === 'cornhole');

    const lblAway = document.getElementById('score-lbl-away');
    const lblHome = document.getElementById('score-lbl-home');
    if (lblAway) lblAway.textContent = scoreLabel.toUpperCase();
    if (lblHome) lblHome.textContent = scoreLabel.toUpperCase();

    const hitsRow1 = document.getElementById('team1-hits-row');
    const hitsRow2 = document.getElementById('team2-hits-row');
    if (hitsRow1) hitsRow1.style.display = isDiamond ? '' : 'none';
    if (hitsRow2) hitsRow2.style.display = isDiamond ? '' : 'none';

    const nowBattingCard = document.getElementById('now-batting-card');
    const lowerGrid = document.getElementById('scoreboard-lower-grid');
    if (nowBattingCard) nowBattingCard.style.display = isDiamond ? 'block' : 'none';
    if (lowerGrid) lowerGrid.style.gridTemplateColumns = isDiamond ? '' : '1fr';

    const courtRotBtn = document.getElementById('btn-court-next-rotation');
    if (courtRotBtn) courtRotBtn.style.display = isVolleyball ? '' : 'none';

    // Active At-Bat / Possession / Serving Team Highlight on Top Scoreboard
    const awayServing = state.volleyball_serving_team_id
        ? (state.volleyball_serving_team_id === state.team2_id)
        : (state.inning_half !== 'bottom');
    const awayBatting = (isVolleyball || isPickleball || isCornhole)
        ? awayServing
        : ((isDiamond || isFlag) ? (state.inning_half === 'top') : (state.batting_team_name === state.team2_name));
    const showPossHighlight = isDiamond || isFlag || isVolleyball || isPickleball || isCornhole;
    const awayBox = document.getElementById('score-box-away');
    const homeBox = document.getElementById('score-box-home');
    const awayPill = document.getElementById('away-at-bat-pill');
    const homePill = document.getElementById('home-at-bat-pill');
    if (awayBox) {
        awayBox.classList.toggle('batting-active', showPossHighlight && awayBatting);
        awayBox.classList.toggle('batting-inactive', showPossHighlight && !awayBatting);
    }
    if (homeBox) {
        homeBox.classList.toggle('batting-active', showPossHighlight && !awayBatting);
        homeBox.classList.toggle('batting-inactive', showPossHighlight && awayBatting);
    }
    const pbServerNum = state.pickleball_server_number || 2;
    const pillLabel = isFlag
        ? '🏈 POSSESSION'
        : (isVolleyball
            ? '🏐 SERVING'
            : (isPickleball
                ? (state.pickleball_is_singles ? '🏓 SERVING' : `🏓 SERVING (Server ${pbServerNum})`)
                : (isCornhole ? '🎯 THROWS FIRST' : '⚾ AT BAT')));
    if (awayPill) {
        awayPill.textContent = pillLabel;
        awayPill.style.display = (showPossHighlight && awayBatting) ? 'inline-block' : 'none';
    }
    if (homePill) {
        homePill.textContent = pillLabel;
        homePill.style.display = (showPossHighlight && !awayBatting) ? 'inline-block' : 'none';
    }

    // Adapt UI for Diamond Sports vs Basketball vs Flag Football vs Soccer vs Volleyball vs Generic
    const diamondSection = document.getElementById('diamond-section');
    const nonDiamondQuick = document.getElementById('non-diamond-quick-score');
    const outsContainer = document.getElementById('outs-container');
    const diamondGrid = document.getElementById('diamond-action-grid');
    const courtGrid = document.getElementById('court-action-grid');
    const flagFieldWrap = document.getElementById('flag-field-wrap');
    const flagGrid = document.getElementById('flag-football-action-grid');
    const soccerGrid = document.getElementById('soccer-action-grid');
    const pbGrid = document.getElementById('pickleball-action-grid');
    const chGrid = document.getElementById('cornhole-action-grid');
    const isCustomNonDiamond = isBasketball || isFlag || isSoccer || isVolleyball || isPickleball || isCornhole;
    if (diamondSection) diamondSection.style.display = isDiamond ? 'block' : 'none';
    if (nonDiamondQuick) nonDiamondQuick.style.display = (!isDiamond && !isCustomNonDiamond) ? 'block' : 'none';
    if (outsContainer) outsContainer.style.display = isDiamond ? 'inline' : 'none';
    if (diamondGrid) diamondGrid.style.display = isDiamond ? 'block' : 'none';
    if (courtGrid) courtGrid.style.display = (!isDiamond && !isCustomNonDiamond) ? 'grid' : 'none';
    if (flagFieldWrap) flagFieldWrap.style.display = isFlag ? 'block' : 'none';
    if (flagGrid) flagGrid.style.display = isFlag ? 'block' : 'none';
    if (soccerGrid) soccerGrid.style.display = isSoccer ? 'block' : 'none';
    if (pbGrid) pbGrid.style.display = isPickleball ? 'block' : 'none';
    if (chGrid) chGrid.style.display = isCornhole ? 'block' : 'none';

    flagClockBaseSec = Number(state.clock_seconds_remaining !== undefined ? state.clock_seconds_remaining : 1200);
    flagClockBaseTs = Date.now();
    flagClockRunning = !!state.clock_running;
    updateFlagClockPillUI();

    const flagMeta1 = document.getElementById('team1-flag-meta');
    const flagMeta2 = document.getElementById('team2-flag-meta');
    if (flagMeta1) flagMeta1.style.display = isFlag ? 'block' : 'none';
    if (flagMeta2) flagMeta2.style.display = isFlag ? 'block' : 'none';
    const nudgeAway = document.getElementById('score-nudge-away');
    const nudgeHome = document.getElementById('score-nudge-home');
    if (nudgeAway) nudgeAway.style.display = (isFlag || isSoccer || isVolleyball || isPickleball) ? 'none' : 'flex';
    if (nudgeHome) nudgeHome.style.display = (isFlag || isSoccer || isVolleyball || isPickleball) ? 'none' : 'flex';
    if (isSoccer) {
        const clockBtn = document.getElementById('btn-soccer-clock-toggle');
        if (clockBtn) {
            clockBtn.textContent = state.clock_running ? '⏸ Pause Clock' : '▶ Start Clock';
            clockBtn.style.background = state.clock_running ? '#d97706' : '#16a34a';
        }
        const advSocBtn = document.getElementById('btn-soccer-advance-period');
        if (advSocBtn) {
            const curH = Number(state.current_inning || 1);
            advSocBtn.textContent = curH < 2
                ? '▶ Advance to Half 2 (Halftime)'
                : `▶ Advance to ET ${curH - 1}`;
        }
    }
    if (isFlag) {
        renderFlagFieldStrip(state);
        const driveControls = document.getElementById('flag-drive-controls');
        const patControls = document.getElementById('flag-pat-controls');
        const patPending = !!state.flag_pat_pending;
        if (driveControls) driveControls.style.display = patPending ? 'none' : 'block';
        if (patControls) patControls.style.display = patPending ? 'block' : 'none';
        const patBanner = document.getElementById('flag-pat-banner-text');
        if (patBanner && patPending) {
            const patTeamName = state.flag_pat_team === 'team1' ? state.team1_name : state.team2_name;
            patBanner.textContent = `🏈 TOUCHDOWN ${patTeamName}! Attempt Extra Point (PAT):`;
        }
        const nextDownBtn = document.getElementById('btn-flag-next-down');
        if (nextDownBtn) {
            const d = Number(state.flag_down || 1);
            nextDownBtn.textContent = d >= 4 ? 'Turnover on Downs' : `Next Down (${getFlagDownOrdinal(d + 1)})`;
        }
        const toHome = state.team1_timeouts_remaining !== undefined ? state.team1_timeouts_remaining : 3;
        const toAway = state.team2_timeouts_remaining !== undefined ? state.team2_timeouts_remaining : 3;
        const flagToHome = document.getElementById('team1-flag-to-val');
        const flagToAway = document.getElementById('team2-flag-to-val');
        if (flagToHome) flagToHome.textContent = toHome;
        if (flagToAway) flagToAway.textContent = toAway;
        const btnFlagToHomeVal = document.getElementById('btn-flag-to-home-val');
        const btnFlagToAwayVal = document.getElementById('btn-flag-to-away-val');
        if (btnFlagToHomeVal) btnFlagToHomeVal.textContent = toHome;
        if (btnFlagToAwayVal) btnFlagToAwayVal.textContent = toAway;
        const shortName = (full, fb) => {
            const pts = (full || '').trim().split(/\s+/).filter(Boolean);
            return pts.length ? pts[pts.length - 1] : fb;
        };
        const btnFlagToAwayName = document.getElementById('btn-flag-to-away-name');
        const btnFlagToHomeName = document.getElementById('btn-flag-to-home-name');
        if (btnFlagToAwayName) btnFlagToAwayName.textContent = shortName(state.team2_name, 'Away');
        if (btnFlagToHomeName) btnFlagToHomeName.textContent = shortName(state.team1_name, 'Home');
        const btnFlagToHome = document.getElementById('btn-flag-to-home');
        const btnFlagToAway = document.getElementById('btn-flag-to-away');
        if (btnFlagToHome) btnFlagToHome.disabled = toHome <= 0;
        if (btnFlagToAway) btnFlagToAway.disabled = toAway <= 0;

        const advFlagBtn = document.getElementById('btn-flag-advance-period');
        if (advFlagBtn) {
            const curH = Number(state.current_inning || 1);
            advFlagBtn.textContent = curH < 2
                ? '▶ Advance to Half 2 (Halftime)'
                : `▶ Advance to OT ${curH - 1}`;
        }
    }

    // Basketball specifics
    const bballGrid = document.getElementById('basketball-action-grid');
    if (bballGrid) bballGrid.style.display = isBasketball ? 'block' : 'none';
    const possWrap = document.getElementById('possession-arrow-wrap');
    if (possWrap) possWrap.style.display = isBasketball ? 'block' : 'none';
    const possBtn = document.getElementById('btn-possession-arrow');
    if (possBtn && isBasketball) {
        possBtn.textContent = state.possession_side === 'home' ? 'Home Possession ►' : '◄ Away Possession';
    }
    document.getElementById('team1-bonus-wrap').style.display = isBasketball ? 'block' : 'none';
    document.getElementById('team2-bonus-wrap').style.display = isBasketball ? 'block' : 'none';
    if (isBasketball) {
        const toHome = state.team1_timeouts_remaining !== undefined ? state.team1_timeouts_remaining : 3;
        const toAway = state.team2_timeouts_remaining !== undefined ? state.team2_timeouts_remaining : 3;
        document.getElementById('team1-fouls-val').textContent = state.team1_fouls || 0;
        document.getElementById('team2-fouls-val').textContent = state.team2_fouls || 0;
        const toHomeEl = document.getElementById('team1-to-val');
        const toAwayEl = document.getElementById('team2-to-val');
        if (toHomeEl) toHomeEl.textContent = toHome;
        if (toAwayEl) toAwayEl.textContent = toAway;
        const btnToHomeVal = document.getElementById('btn-to-home-val');
        const btnToAwayVal = document.getElementById('btn-to-away-val');
        if (btnToHomeVal) btnToHomeVal.textContent = toHome;
        if (btnToAwayVal) btnToAwayVal.textContent = toAway;
        const btnToHome = document.getElementById('btn-timeout-home');
        const btnToAway = document.getElementById('btn-timeout-away');
        if (btnToHome) btnToHome.disabled = toHome <= 0;
        if (btnToAway) btnToAway.disabled = toAway <= 0;

        const b1 = document.getElementById('team1-bonus-badge');
        if (state.team1_double_bonus) { b1.textContent = 'DOUBLE BONUS'; b1.className = 'bonus-badge double-bonus-active'; b1.style.display = 'inline-block'; }
        else if (state.team1_bonus) { b1.textContent = 'BONUS (1-and-1)'; b1.className = 'bonus-badge bonus-active'; b1.style.display = 'inline-block'; }
        else { b1.textContent = ''; b1.className = 'bonus-badge'; b1.style.display = 'none'; }

        const b2 = document.getElementById('team2-bonus-badge');
        if (state.team2_double_bonus) { b2.textContent = 'DOUBLE BONUS'; b2.className = 'bonus-badge double-bonus-active'; b2.style.display = 'inline-block'; }
        else if (state.team2_bonus) { b2.textContent = 'BONUS (1-and-1)'; b2.className = 'bonus-badge bonus-active'; b2.style.display = 'inline-block'; }
        else { b2.textContent = ''; b2.className = 'bonus-badge'; b2.style.display = 'none'; }

        const advQBtn = document.getElementById('btn-advance-quarter');
        if (advQBtn) {
            const curQ = state.current_inning || 1;
            advQBtn.textContent = curQ < 4
                ? `▶ Advance to Quarter ${curQ + 1}${curQ === 2 ? ' (Halftime Foul Reset)' : ''}`
                : `▶ Advance to OT ${curQ - 3}`;
        }
    }

    // Volleyball specifics
    document.getElementById('volleyball-court-controls').style.display = isVolleyball ? 'block' : 'none';
    if (isVolleyball && state.volleyball_sets && state.volleyball_sets.length) {
        const setLines = state.volleyball_sets.map(s => `Set ${s.set}: ${s.winner} (${s.team1_score}-${s.team2_score})`).join(' &bull; ');
        document.getElementById('volleyball-sets-summary').innerHTML = `<strong>Sets Completed:</strong> ${setLines}`;
    }

    // Pickleball specifics
    if (isPickleball) {
        const servingName = awayServing ? (state.team2_name || 'Away') : (state.team1_name || 'Home');
        const btnPbPoint = document.getElementById('btn-pb-point');
        const btnPbFault = document.getElementById('btn-pb-fault');
        const btnPbFormat = document.getElementById('btn-pb-format');
        const pbSummary = document.getElementById('pickleball-games-summary');
        if (btnPbPoint) btnPbPoint.textContent = `🏓 +1 Point — ${servingName}`;
        if (btnPbFault) {
            btnPbFault.textContent = (state.pickleball_is_singles || (state.pickleball_server_number || 2) >= 2)
                ? '🔄 Fault → Side Out'
                : '🔄 Fault → Server 2';
        }
        if (btnPbFormat) {
            btnPbFormat.textContent = state.pickleball_is_singles
                ? 'Mode: Singles (Switch to Doubles)'
                : 'Mode: Doubles (Switch to Singles)';
        }
        if (pbSummary) {
            if (state.volleyball_sets && state.volleyball_sets.length) {
                const gLines = state.volleyball_sets.map(s => `Game ${s.set}: ${s.winner} (${s.home}-${s.away})`).join(' &bull; ');
                pbSummary.innerHTML = `<strong>Games Completed:</strong> ${gLines}`;
            } else {
                pbSummary.textContent = 'Games to 11 (Win by 2) • Side-out scoring (only serving team scores)';
            }
        }
    }

    if (isCornhole) {
        const btnBust = document.getElementById('btn-ch-bust');
        if (btnBust) {
            btnBust.textContent = state.cornhole_bust_to_15
                ? 'Rule: Bust to 15 (Switch to 21+)'
                : 'Rule: Standard 21+ (Enable Bust to 15)';
        }
        renderCornholeCalc();
    }
    const sbRunLimit = document.getElementById('scoreboard-run-limit');
    if (sbRunLimit) {
        if (isDiamond && state.inning_run_limit) {
            sbRunLimit.style.display = 'inline';
            const rc = document.getElementById('inning-run-count');
            const rm = document.getElementById('inning-run-max');
            if (rc) rc.textContent = state.current_half_runs || 0;
            if (rm) rm.textContent = state.inning_run_limit;
        } else {
            sbRunLimit.style.display = 'none';
        }
    }

    // Dynamic sport labels & Share button label
    const flipText = document.getElementById('flip-half-btn-text');
    if (flipText) flipText.textContent = getDynamicPeriodActionLabel(state);
    const tieBtn = document.getElementById('btn-tiebreaker-kebab');
    if (tieBtn) tieBtn.style.display = isDiamond ? 'block' : 'none';
    const shareLbl = document.getElementById('btn-dynamic-share-label');
    if (shareLbl && shareLbl.textContent !== '✓ Link Copied!') {
        const isDone = (state.status === 'completed' || state.status === 'disputed');
        shareLbl.textContent = isDone ? 'Share Box Score' : 'Share Public GameCast';
    }

    // Mercy Rule Banner
    const mercyBanner = document.getElementById('mercy-rule-banner');
    if (state.mercy_rule_alert && state.mercy_rule_alert.triggered) {
        mercyBanner.style.display = 'flex';
        document.getElementById('mercy-rule-msg').textContent = state.mercy_rule_alert.message;
    } else {
        mercyBanner.style.display = 'none';
    }

    // Walk-Off Banner
    const walkOffBanner = document.getElementById('walk-off-banner');
    if (walkOffBanner) {
        if (state.walk_off_alert && state.walk_off_alert.triggered) {
            walkOffBanner.style.display = 'flex';
            const woMsg = document.getElementById('walk-off-msg');
            if (woMsg) woMsg.textContent = state.walk_off_alert.message;
        } else {
            walkOffBanner.style.display = 'none';
        }
    }

    // Count & Out dots update
    if (isDiamond) {
        const balls = state.balls || 0;
        const strikes = state.strikes || 0;
        const outs = state.outs || 0;
        document.getElementById('ball-dot-1').className = 'count-dot' + (balls >= 1 ? ' filled-ball' : '');
        document.getElementById('ball-dot-2').className = 'count-dot' + (balls >= 2 ? ' filled-ball' : '');
        document.getElementById('ball-dot-3').className = 'count-dot' + (balls >= 3 ? ' filled-ball' : '');
        document.getElementById('strike-dot-1').className = 'count-dot' + (strikes >= 1 ? ' filled-strike' : '');
        document.getElementById('strike-dot-2').className = 'count-dot' + (strikes >= 2 ? ' filled-strike' : '');
        const out1 = document.getElementById('out-dot-1');
        const out2 = document.getElementById('out-dot-2');
        if (out1) out1.className = 'count-dot' + (outs >= 1 ? ' filled-out' : '');
        if (out2) out2.className = 'count-dot' + (outs >= 2 ? ' filled-out' : '');
        const cfBadge = document.getElementById('courtesy-foul-badge');
        if (state.courtesy_foul_used) {
            cfBadge.style.display = 'inline-block';
        } else {
            cfBadge.style.display = 'none';
        }

        // Smart Context-Aware Button Labels & States
        const hasBatter = !!state.current_batter;
        document.querySelectorAll('#diamond-action-grid .control-group-grid button').forEach(btn => {
            btn.disabled = !hasBatter;
        });
        const dpBtn = document.getElementById('btn-double-play');
        const hasRunner = !!(state.runner_on_first || state.runner_on_second || state.runner_on_third);
        if (dpBtn) {
            dpBtn.disabled = (!hasBatter || !hasRunner || (state.outs || 0) >= 2);
        }
        const errBtn = document.getElementById('btn-error-advance');
        if (errBtn) {
            errBtn.disabled = (!hasBatter || !(errorEligibleOnCurrentPlay && hasRunner));
        }
        const ballBtn = document.getElementById('btn-count-ball');
        if (ballBtn) {
            ballBtn.textContent = balls >= 3 ? '+ Ball (Walk)' : '+ Ball';
        }
        const strikeBtn = document.getElementById('btn-count-strike');
        if (strikeBtn) {
            strikeBtn.textContent = strikes >= 2 ? '+ Strike (K)' : '+ Strike';
        }
        const foulBtn = document.getElementById('btn-count-foul');
        if (foulBtn) {
            const courtesyAllowed = state.allow_courtesy_foul !== false;
            const willRetireOnFoul = strikes >= 2 && (!courtesyAllowed || !!state.courtesy_foul_used);
            foulBtn.textContent = willRetireOnFoul ? 'Foul (Out)' : 'Foul Ball';
        }
    }

    const battingBadge = document.getElementById('batting-team-badge');
    if (isDiamond) {
        document.getElementById('inning-half-label').textContent = state.inning_half_display;
        document.getElementById('inning-number').textContent = state.current_inning;
        document.getElementById('outs-display').textContent = `${state.outs} Out${state.outs === 1 ? '' : 's'}`;
        if (battingBadge) battingBadge.textContent = `At Bat: ${state.batting_team_name}`;
    } else if (isBasketball && (state.current_inning || 1) > 4) {
        document.getElementById('inning-half-label').textContent = 'OT';
        document.getElementById('inning-number').textContent = (state.current_inning - 4);
        if (battingBadge) battingBadge.textContent = `Possession / Serve: ${state.batting_team_name}`;
    } else if (isFlag && (state.current_inning || 1) > 2) {
        document.getElementById('inning-half-label').textContent = 'OT';
        document.getElementById('inning-number').textContent = (state.current_inning - 2);
        if (battingBadge) battingBadge.textContent = `Possession: ${state.batting_team_name}`;
    } else if (isFlag) {
        document.getElementById('inning-half-label').textContent = 'Half';
        document.getElementById('inning-number').textContent = state.current_inning || 1;
        if (battingBadge) battingBadge.textContent = `Possession: ${state.batting_team_name}`;
    } else if (isSoccer && (state.current_inning || 1) > 2) {
        document.getElementById('inning-half-label').textContent = 'ET';
        document.getElementById('inning-number').textContent = (state.current_inning - 2);
    } else if (isSoccer) {
        document.getElementById('inning-half-label').textContent = 'Half';
        document.getElementById('inning-number').textContent = state.current_inning || 1;
    } else if (isVolleyball) {
        document.getElementById('inning-half-label').textContent = 'Set';
        document.getElementById('inning-number').textContent = state.current_set || 1;
    } else if (isPickleball) {
        document.getElementById('inning-half-label').textContent = `Game ${state.current_set || 1} • Call:`;
        document.getElementById('inning-number').textContent = state.pickleball_score_call || '0 – 0 – 2';
    } else if (isCornhole) {
        document.getElementById('inning-half-label').textContent = 'Round';
        document.getElementById('inning-number').textContent = state.current_inning || 1;
    } else {
        document.getElementById('inning-half-label').textContent = periodLabel;
        document.getElementById('inning-number').textContent = state.current_inning;
        if (battingBadge) battingBadge.textContent = `Possession / Serve: ${state.batting_team_name}`;
    }

    document.getElementById('base-1B').classList.toggle('occupied', !!state.runner_on_first);
    document.getElementById('base-2B').classList.toggle('occupied', !!state.runner_on_second);
    document.getElementById('base-3B').classList.toggle('occupied', !!state.runner_on_third);

    const runnersMap = state.runners || {};
    [
        ['1B', state.runner_on_first, runnersMap['1B'], 'runner-tag-1B'],
        ['2B', state.runner_on_second, runnersMap['2B'], 'runner-tag-2B'],
        ['3B', state.runner_on_third, runnersMap['3B'], 'runner-tag-3B'],
    ].forEach(([base, occ, runnerObj, tagId]) => {
        const tag = document.getElementById(tagId);
        if (!tag) return;
        const lbl = occ ? formatRunnerTag(runnerObj) : '';
        if (occ && lbl) {
            tag.textContent = lbl;
            tag.style.display = 'inline-block';
        } else {
            tag.style.display = 'none';
        }
    });

    const walkupBtnRow = document.getElementById('walkup-btn-row');
    if (state.current_batter) {
        const j = state.current_batter.jersey_number !== null ? `#${state.current_batter.jersey_number} ` : '';
        document.getElementById('current-batter-name').textContent = `${j}${state.current_batter.name}`;
        document.getElementById('current-batter-song').textContent = state.current_batter.walkup_song_title
            ? `Walk-Up: ${state.current_batter.walkup_song_title} (${state.current_batter.walkup_duration_seconds}s clip)`
            : 'No walk-up song uploaded';
        if (walkupBtnRow) {
            walkupBtnRow.style.display = state.current_batter.walkup_song_url ? 'inline-flex' : 'none';
        }
    } else {
        document.getElementById('current-batter-name').textContent = 'Ready for Next Batter';
        document.getElementById('current-batter-song').textContent = 'Tap Next Batter when the hitter steps up to cue walk-up audio.';
        if (walkupBtnRow) walkupBtnRow.style.display = 'none';
    }

    document.getElementById('on-deck-batter-name').textContent = state.on_deck_batter
        ? state.on_deck_batter.name
        : '--';
    const holeEl = document.getElementById('in-the-hole-batter-name');
    if (holeEl) {
        holeEl.textContent = state.in_the_hole_batter ? state.in_the_hole_batter.name : '--';
    }
    const loRow = document.getElementById('last-out-row');
    const loName = document.getElementById('last-out-name');
    if (loRow && loName) {
        if (state.last_out) {
            loName.textContent = formatRunnerFull(state.last_out, '--');
            loRow.style.display = 'block';
        } else {
            loRow.style.display = 'none';
        }
    }

    // Full-Width Smart Next Batter Bar
    const nextBatterBar = document.getElementById('btn-next-batter-bar');
    const nextBatterLbl = document.getElementById('next-batter-bar-label');
    const isReadyForNext = !!atBatResolved || !state.current_batter;
    if (nextBatterBar) {
        nextBatterBar.classList.toggle('ready', isReadyForNext);
    }
    if (nextBatterLbl) {
        if (state.on_deck_batter && state.on_deck_batter.name) {
            nextBatterLbl.textContent = isReadyForNext
                ? `▶ Bring Up Next Batter: ${state.on_deck_batter.name}`
                : `▶ Next Batter: ${state.on_deck_batter.name}`;
        } else {
            nextBatterLbl.textContent = '▶ Next Batter / Rotation';
        }
    }

    const logEl = document.getElementById('play-by-play-list');
    const tickerEl = document.getElementById('last-play-ticker-text');
    if (state.play_by_play && state.play_by_play.length) {
        if (logEl) {
            logEl.innerHTML = state.play_by_play.map(item => `<li style="margin-bottom:0.35rem;">${item}</li>`).join('');
        }
        if (tickerEl) {
            tickerEl.textContent = state.play_by_play[0];
            tickerEl.style.color = 'var(--text)';
        }
    } else {
        if (logEl) logEl.innerHTML = '<li style="color:var(--text-muted);">No plays logged yet.</li>';
        if (tickerEl) {
            tickerEl.textContent = 'No plays logged yet.';
            tickerEl.style.color = 'var(--text-muted)';
        }
    }

    const currentBatterId = state.current_batter ? state.current_batter.id : null;
    renderLineup('team2-lineup-container', state.team2_lineup, currentBatterId);
    renderLineup('team1-lineup-container', state.team1_lineup, currentBatterId);

    // Undo button state
    const undoPad = document.getElementById('btn-undo-pad');
    if (undoPad) {
        undoPad.style.opacity = state.can_undo ? '1' : '0.5';
    }

    // Handle situational play announcement commentary (Uecker / Madden / NBA Jam)
    if (state.announcement && window.DugoutSoundboard) {
        window.DugoutSoundboard.handlePlayAnnouncement(state.announcement);
    }

    // Handle batter introduction PA announcement chained into walk-up track
    if (state.trigger_walkup === true && document.getElementById('auto-walkup-toggle').checked) {
        if (window.DugoutSoundboard && state.batter_intro) {
            window.DugoutSoundboard.handleBatterSequence(state.batter_intro, () => {
                playCurrentWalkup();
            });
        } else {
            playCurrentWalkup();
        }
    }

    // Prompt if a designated courtesy runner is configured for the batter who just reached base
    if (state.courtesy_runner_prompt) {
        openCourtesyPromptModal(state.courtesy_runner_prompt);
    }
}

// Client-Side Action Dispatcher
async function sendAction(action, extraPayload = {}) {
    const payload = { action, ...extraPayload };
    const prevSnapshot = gameState ? { ...gameState } : null;

    if (!navigator.onLine) {
        pushOfflineQueue(payload);
        return;
    }

    let res;
    let data;
    try {
        res = await fetch(ACTION_URL, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': CSRF_TOKEN
            },
            body: JSON.stringify(payload)
        });

        if (res.status === 423) {
            data = await res.json();
            document.getElementById('scorer-lock-banner').style.display = 'flex';
            document.getElementById('active-scorer-msg').innerHTML =
                `Scores are currently being recorded by <strong>${data.active_scorer}</strong>. You are in view-only spectator mode.`;
            return;
        }

        if (!res.ok) {
            pushOfflineQueue(payload);
            return;
        }
        data = await res.json();
    } catch (e) {
        pushOfflineQueue(payload);
        return;
    }

    try {
        resolveOutcomeTracking(action, prevSnapshot, data);
        renderState(data);
    } catch (err) {
        console.error('Failed to render dugout state:', err);
    }
}

async function flushOfflineQueue() {
    const queue = getOfflineQueue();
    if (!queue.length || !navigator.onLine) return;

    try {
        const res = await fetch(SYNC_URL, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': CSRF_TOKEN
            },
            body: JSON.stringify({ actions: queue })
        });
        if (res.ok) {
            const data = await res.json();
            clearOfflineQueue();
            renderState(data);
        }
    } catch (e) {}
}

// Cornhole Round Bag Calculator
const cornholeBags = { away_in: 0, away_on: 0, home_in: 0, home_on: 0 };

function adjustCornholeBag(side, kind, delta) {
    const inKey = `${side}_in`;
    const onKey = `${side}_on`;
    const targetKey = kind === 'in' ? inKey : onKey;
    const otherKey = kind === 'in' ? onKey : inKey;
    const nextVal = cornholeBags[targetKey] + delta;
    if (nextVal < 0 || nextVal + cornholeBags[otherKey] > 4) return;
    cornholeBags[targetKey] = nextVal;
    renderCornholeCalc();
}

function renderCornholeCalc() {
    const awayInEl = document.getElementById('ch-away-in');
    if (!awayInEl) return;
    awayInEl.textContent = cornholeBags.away_in;
    document.getElementById('ch-away-on').textContent = cornholeBags.away_on;
    document.getElementById('ch-home-in').textContent = cornholeBags.home_in;
    document.getElementById('ch-home-on').textContent = cornholeBags.home_on;

    const awayCount = cornholeBags.away_in + cornholeBags.away_on;
    const homeCount = cornholeBags.home_in + cornholeBags.home_on;
    const awayPts = cornholeBags.away_in * 3 + cornholeBags.away_on;
    const homePts = cornholeBags.home_in * 3 + cornholeBags.home_on;

    document.getElementById('ch-away-meta').textContent = `${awayCount}/4 bags • ${awayPts} pts`;
    document.getElementById('ch-home-meta').textContent = `${homeCount}/4 bags • ${homePts} pts`;

    const awayName = (gameState && gameState.team2_name) ? gameState.team2_name : 'Away';
    const homeName = (gameState && gameState.team1_name) ? gameState.team1_name : 'Home';
    const diff = awayPts - homePts;
    const preview = document.getElementById('ch-net-preview');
    if (preview) {
        if (diff > 0) {
            preview.textContent = `Net: ${awayName} +${diff} (${awayPts} vs ${homePts})`;
        } else if (diff < 0) {
            preview.textContent = `Net: ${homeName} +${-diff} (${homePts} vs ${awayPts})`;
        } else {
            preview.textContent = `Wash — 0 pts (${awayPts} vs ${homePts})`;
        }
    }
}

function submitCornholeRound() {
    const payload = { ...cornholeBags };
    cornholeBags.away_in = 0;
    cornholeBags.away_on = 0;
    cornholeBags.home_in = 0;
    cornholeBags.home_on = 0;
    renderCornholeCalc();
    sendAction('cornhole_submit_round', payload);
}

// Initial Boot
document.addEventListener('DOMContentLoaded', () => {
    updateConnectionBadge();
    updateQueueIndicator();
    const savedMode = localStorage.getItem(MODE_STORAGE_KEY) || 'detailed';
    setConsoleMode(savedMode);

    // Initial state fetch
    sendAction('toggle_attendance', {noop: true});

    // Smooth 1s game clock tick & periodic sync for Flag Football Ref Timers
    setInterval(updateFlagClockPillUI, 1000);
    setInterval(async () => {
        if (!gameState || gameState.sport !== 'flag_football' || typeof LIVE_STATE_URL === 'undefined') return;
        try {
            const res = await fetch(LIVE_STATE_URL);
            if (res.ok) {
                const liveData = await res.json();
                renderState(liveData);
            }
        } catch (e) {}
    }, 5000);
});
