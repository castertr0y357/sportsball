/**
 * Mobile-First Flag Football Ref Timer Engine
 * Manages the 20:00 Master Half Clock, 25s Play Clock, 7.0s Pass Clock,
 * WebAudio + haptic alerts, 2-minute stop-clock rule, and live sync.
 */
(function () {
    let refState = window.REF_INITIAL_STATE || {};
    let soundEnabled = true;
    let audioCtx = null;

    let gameClockSeconds = Number(refState.clock_seconds_remaining !== undefined ? refState.clock_seconds_remaining : 1200);
    let gameClockRunning = !!refState.clock_running;
    let twoMinWarned = gameClockSeconds <= 120;
    let halfEndHorned = gameClockSeconds <= 0;

    let playClockSeconds = 25;
    let playClockRunning = false;
    let playFiveSecWarned = false;
    let playExpiredHorned = false;

    let passClockDeciseconds = 70; // 7.0s in tenths
    let passClockRunning = false;
    let passExpiredHorned = false;

    let timeoutSeconds = 60;
    let timeoutRunning = false;
    let timeoutTenSecWarned = false;
    let timeoutExpiredHorned = false;
    let timeoutTeamLabel = '';

    let isLivePlay = false;
    let currentPlayType = 'pass';
    let periodEndPending = false;

    function getShortTeamName(fullName, fallback) {
        const parts = (fullName || '').trim().split(/\s+/).filter(Boolean);
        return parts.length ? parts[parts.length - 1] : fallback;
    }

    function ensureAudioCtx() {
        if (!audioCtx) {
            const Ctx = window.AudioContext || window.webkitAudioContext;
            if (Ctx) audioCtx = new Ctx();
        }
        if (audioCtx && audioCtx.state === 'suspended') {
            audioCtx.resume().catch(() => {});
        }
        return audioCtx;
    }

    function playTone(freq, durationMs, type = 'sine', count = 1, gapMs = 90) {
        if (!soundEnabled) return;
        const ctx = ensureAudioCtx();
        if (!ctx) return;
        for (let i = 0; i < count; i++) {
            const start = ctx.currentTime + i * ((durationMs + gapMs) / 1000);
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = type;
            osc.frequency.setValueAtTime(freq, start);
            gain.gain.setValueAtTime(0.28, start);
            gain.gain.exponentialRampToValueAtTime(0.001, start + durationMs / 1000);
            osc.connect(gain);
            gain.connect(ctx.destination);
            osc.start(start);
            osc.stop(start + durationMs / 1000);
        }
    }

    function vibrateDevice(pattern) {
        if (navigator.vibrate) {
            try { navigator.vibrate(pattern); } catch (e) {}
        }
    }

    function formatClock(totalSec) {
        const clamped = Math.max(0, Math.floor(totalSec));
        const mins = Math.floor(clamped / 60);
        const secs = clamped % 60;
        return `${mins}:${secs < 10 ? '0' : ''}${secs}`;
    }

    function getOrdinal(n) {
        return { 1: '1st', 2: '2nd', 3: '3rd', 4: '4th' }[n] || `${n}th`;
    }

    function setLastEvent(text) {
        const el = document.getElementById('ref-last-event');
        if (el) el.textContent = text;
    }

    function renderScoreStrip(state) {
        if (!state) return;
        refState = state;
        const awayPts = document.getElementById('ref-score-away');
        const homePts = document.getElementById('ref-score-home');
        if (awayPts && state.team2_score !== undefined) awayPts.textContent = state.team2_score;
        if (homePts && state.team1_score !== undefined) homePts.textContent = state.team1_score;

        const isAwayOff = state.inning_half !== 'bottom';
        const boxAway = document.getElementById('ref-box-away');
        const boxHome = document.getElementById('ref-box-home');
        const possAway = document.getElementById('ref-poss-away');
        const possHome = document.getElementById('ref-poss-home');
        if (boxAway) boxAway.classList.toggle('has-ball', isAwayOff);
        if (boxHome) boxHome.classList.toggle('has-ball', !isAwayOff);
        if (possAway) possAway.style.display = isAwayOff ? 'inline' : 'none';
        if (possHome) possHome.style.display = !isAwayOff ? 'inline' : 'none';

        const sit = document.getElementById('ref-situation-line');
        if (sit) {
            const curH = Number(state.current_inning || 1);
            const periodStr = curH > 2 ? `OT ${curH - 2}` : `Half ${curH}`;
            const downStr = `${getOrdinal(Number(state.flag_down || 1))} Down`;
            const ydStr = state.flag_yardline_label || `Yard ${state.flag_yardline || 10}`;
            sit.textContent = `${periodStr} • ${downStr} • ${ydStr}`;
        }

        const quickDrive = document.getElementById('ref-quick-drive');
        const quickPat = document.getElementById('ref-quick-pat');
        const patPending = !!state.flag_pat_pending;
        if (quickDrive) quickDrive.style.display = patPending ? 'none' : 'grid';
        if (quickPat) quickPat.style.display = patPending ? 'grid' : 'none';

        const toHome = state.team1_timeouts_remaining !== undefined ? state.team1_timeouts_remaining : 3;
        const toAway = state.team2_timeouts_remaining !== undefined ? state.team2_timeouts_remaining : 3;
        const toHomeEl = document.getElementById('ref-to-home-val');
        const toAwayEl = document.getElementById('ref-to-away-val');
        if (toHomeEl) toHomeEl.textContent = toHome;
        if (toAwayEl) toAwayEl.textContent = toAway;
        const toAwayName = document.getElementById('ref-to-away-name');
        const toHomeName = document.getElementById('ref-to-home-name');
        if (toAwayName) toAwayName.textContent = getShortTeamName(state.team2_name, 'Away');
        if (toHomeName) toHomeName.textContent = getShortTeamName(state.team1_name, 'Home');
        const btnToHome = document.getElementById('btn-ref-to-home');
        const btnToAway = document.getElementById('btn-ref-to-away');
        if (btnToHome) btnToHome.disabled = toHome <= 0;
        if (btnToAway) btnToAway.disabled = toAway <= 0;
    }

    function renderTimeoutBanner() {
        const banner = document.getElementById('ref-timeout-banner');
        const label = document.getElementById('ref-timeout-label');
        const timerEl = document.getElementById('ref-timeout-countdown');
        if (!banner) return;
        const visible = timeoutRunning || timeoutExpiredHorned;
        banner.style.display = visible ? 'flex' : 'none';
        if (label) label.textContent = `${timeoutTeamLabel} Timeout`;
        if (timerEl) timerEl.textContent = `${Math.max(0, timeoutSeconds)}s`;
    }

    function renderClocks() {
        const gcEl = document.getElementById('ref-game-clock');
        const twoMinEl = document.getElementById('ref-two-min-badge');
        const toggleBtn = document.getElementById('btn-ref-clock-toggle');
        if (gcEl) {
            gcEl.textContent = formatClock(gameClockSeconds);
            gcEl.classList.toggle('is-two-min', gameClockSeconds <= 120);
        }
        if (twoMinEl) {
            twoMinEl.style.display = gameClockSeconds <= 120 ? 'inline-block' : 'none';
        }
        if (toggleBtn) {
            toggleBtn.textContent = gameClockRunning ? '⏸ Pause Clock' : '▶ Start Clock';
            toggleBtn.style.background = gameClockRunning ? '#d97706' : '#16a34a';
        }

        const pcEl = document.getElementById('ref-play-clock');
        const pcCard = document.getElementById('ref-play-clock-card');
        if (pcEl) pcEl.textContent = `${Math.max(0, playClockSeconds)}s`;
        if (pcCard) {
            pcCard.classList.toggle('is-warning', playClockRunning && playClockSeconds > 0 && playClockSeconds <= 5);
            pcCard.classList.toggle('is-expired', playClockSeconds === 0);
        }

        const passEl = document.getElementById('ref-pass-clock');
        const passCard = document.getElementById('ref-pass-clock-card');
        if (passEl) {
            passEl.textContent = currentPlayType === 'run' && isLivePlay
                ? 'RUN'
                : `${(Math.max(0, passClockDeciseconds) / 10).toFixed(1)}s`;
        }
        if (passCard) {
            passCard.classList.toggle('is-warning', passClockRunning && passClockDeciseconds > 0 && passClockDeciseconds <= 20);
            passCard.classList.toggle('is-expired', passClockDeciseconds === 0);
        }

        const prePanel = document.getElementById('ref-pre-snap-panel');
        const livePanel = document.getElementById('ref-live-play-panel');
        if (prePanel) prePanel.style.display = isLivePlay ? 'none' : 'grid';
        if (livePanel) livePanel.style.display = isLivePlay ? 'grid' : 'none';
    }

    async function postRefAction(action, extraPayload = {}) {
        try {
            const res = await fetch(REF_ACTION_URL, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': REF_CSRF_TOKEN,
                },
                body: JSON.stringify({ action, ...extraPayload }),
            });
            if (res.ok) {
                const data = await res.json();
                renderScoreStrip(data);
                return data;
            }
        } catch (err) {}
        return null;
    }

    function syncClockToServer() {
        return postRefAction('clock_update', {
            remaining: Math.max(0, Math.floor(gameClockSeconds)),
            running: gameClockRunning,
        });
    }

    window.toggleRefSound = function () {
        soundEnabled = !soundEnabled;
        if (soundEnabled) {
            ensureAudioCtx();
            playTone(660, 80, 'sine', 1);
        }
        const btn = document.getElementById('btn-ref-sound');
        if (btn) {
            btn.classList.toggle('is-on', soundEnabled);
            btn.textContent = soundEnabled ? '🔊 Sound: ON' : '🔇 Sound: OFF';
        }
    };

    window.toggleGameClock = function () {
        ensureAudioCtx();
        gameClockRunning = !gameClockRunning;
        if (gameClockSeconds > 0) halfEndHorned = false;
        syncClockToServer();
        renderClocks();
    };

    window.adjustGameClock = function (deltaSec) {
        ensureAudioCtx();
        gameClockSeconds = Math.max(0, gameClockSeconds + deltaSec);
        twoMinWarned = gameClockSeconds <= 120;
        halfEndHorned = gameClockSeconds <= 0;
        syncClockToServer();
        renderClocks();
    };

    window.resetGameClock = function () {
        ensureAudioCtx();
        gameClockSeconds = Number(refState.default_period_minutes || 20) * 60;
        gameClockRunning = false;
        twoMinWarned = false;
        halfEndHorned = false;
        syncClockToServer();
        renderClocks();
        setLastEvent(`Master clock reset to ${formatClock(gameClockSeconds)}.`);
    };

    window.startPlayClock = function () {
        ensureAudioCtx();
        dismissTimeoutBanner();
        playClockSeconds = 25;
        playClockRunning = true;
        playFiveSecWarned = false;
        playExpiredHorned = false;
        renderClocks();
        setLastEvent('25s Play Clock running.');
    };

    window.resetPlayClock = function () {
        playClockSeconds = 25;
        playClockRunning = false;
        playFiveSecWarned = false;
        playExpiredHorned = false;
        renderClocks();
    };

    window.adjustPlayClock = function (deltaSec) {
        ensureAudioCtx();
        playClockSeconds = Math.max(0, Math.min(60, playClockSeconds + deltaSec));
        playFiveSecWarned = playClockSeconds <= 5;
        playExpiredHorned = playClockSeconds <= 0;
        renderClocks();
    };

    window.promptSetPlayClock = function () {
        ensureAudioCtx();
        const raw = window.prompt('Set Play Clock seconds (0 - 60):', String(playClockSeconds));
        if (raw === null) return;
        const parsed = parseInt(raw.trim(), 10);
        if (Number.isNaN(parsed)) return;
        playClockSeconds = Math.max(0, Math.min(60, parsed));
        playFiveSecWarned = playClockSeconds <= 5;
        playExpiredHorned = playClockSeconds <= 0;
        renderClocks();
        setLastEvent(`Play Clock manually set to ${playClockSeconds}s.`);
    };

    window.promptSetGameClock = function () {
        ensureAudioCtx();
        const raw = window.prompt('Set Master Clock (MM:SS or total seconds):', formatClock(gameClockSeconds));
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
        if (nextSec === null) return;
        gameClockSeconds = nextSec;
        twoMinWarned = gameClockSeconds <= 120;
        halfEndHorned = gameClockSeconds <= 0;
        syncClockToServer();
        renderClocks();
        setLastEvent(`Master clock set to ${formatClock(gameClockSeconds)}.`);
    };

    window.refQuickAction = async function (action, payload = {}) {
        ensureAudioCtx();
        if (action === 'flag_touchdown' && gameClockRunning) {
            gameClockRunning = false;
            syncClockToServer();
            renderClocks();
        }
        const data = await postRefAction(action, payload);
        if (data) {
            const details = document.getElementById('ref-quick-actions');
            if (details && data.flag_pat_pending) details.open = true;
            if (data.play_by_play && data.play_by_play.length) {
                setLastEvent(data.play_by_play[0]);
            }
        }
    };

    window.refCallTimeout = async function (teamCode) {
        ensureAudioCtx();
        if (gameClockRunning) {
            gameClockRunning = false;
            await syncClockToServer();
        }
        playClockSeconds = 25;
        playClockRunning = false;
        playFiveSecWarned = false;
        playExpiredHorned = false;

        timeoutTeamLabel = teamCode === 'team1'
            ? getShortTeamName(refState.team1_name, 'Home')
            : getShortTeamName(refState.team2_name, 'Away');
        timeoutSeconds = 60;
        timeoutRunning = true;
        timeoutTenSecWarned = false;
        timeoutExpiredHorned = false;
        renderClocks();
        renderTimeoutBanner();

        await refQuickAction('use_timeout', { team: teamCode });
    };

    window.setTimeoutDuration = function (sec) {
        ensureAudioCtx();
        timeoutSeconds = Number(sec) || 60;
        timeoutRunning = true;
        timeoutTenSecWarned = timeoutSeconds <= 10;
        timeoutExpiredHorned = false;
        renderTimeoutBanner();
    };

    window.dismissTimeoutBanner = function () {
        timeoutRunning = false;
        timeoutExpiredHorned = false;
        renderTimeoutBanner();
    };

    window.dismissGameOverBanner = function () {
        const banner = document.getElementById('ref-game-over-banner');
        if (banner) banner.style.display = 'none';
    };

    async function handlePeriodExpiration() {
        const curH = Number(refState.current_inning || 1);
        if (curH < 2) {
            await postRefAction('advance_period', {});
            gameClockSeconds = Number(refState.default_period_minutes || 20) * 60;
            gameClockRunning = false;
            twoMinWarned = false;
            halfEndHorned = false;
            renderClocks();
            setLastEvent(`Halftime — Auto-advanced to Half 2 (${formatClock(gameClockSeconds)} clock & timeouts reset).`);
        } else {
            const banner = document.getElementById('ref-game-over-banner');
            const titleEl = document.getElementById('ref-game-over-title');
            const scoreEl = document.getElementById('ref-game-over-score');
            if (titleEl) {
                titleEl.textContent = curH > 2
                    ? `🏁 0:00 — End of OT ${curH - 2}`
                    : '🏁 0:00 — End of Regulation';
            }
            if (scoreEl) {
                scoreEl.textContent = `${refState.team2_name || 'Away'} ${refState.team2_score || 0} – ${refState.team1_score || 0} ${refState.team1_name || 'Home'}`;
            }
            if (banner) banner.style.display = 'flex';
            setLastEvent('0:00 — Half 2 complete! Tap Mark Game Final or Start Overtime.');
        }
    }

    window.refMarkGameFinal = async function () {
        ensureAudioCtx();
        await postRefAction('mark_final', {});
        dismissGameOverBanner();
        setLastEvent('Game marked Final!');
    };

    window.refStartOvertime = async function () {
        ensureAudioCtx();
        await postRefAction('advance_period', {});
        dismissGameOverBanner();
        gameClockSeconds = 600;
        gameClockRunning = false;
        twoMinWarned = false;
        halfEndHorned = false;
        await syncClockToServer();
        renderClocks();
        setLastEvent(`Overtime started (${formatClock(gameClockSeconds)} clock set).`);
    };

    window.handleSnap = function () {
        ensureAudioCtx();
        dismissTimeoutBanner();
        closePenaltyPanel();
        isLivePlay = true;
        currentPlayType = 'pass';
        playClockRunning = false;
        playClockSeconds = 25;
        playFiveSecWarned = false;
        playExpiredHorned = false;

        passClockDeciseconds = 70;
        passClockRunning = true;
        passExpiredHorned = false;

        if (!gameClockRunning && gameClockSeconds > 0) {
            gameClockRunning = true;
            syncClockToServer();
        }
        playTone(520, 70, 'triangle', 1);
        renderClocks();
        setLastEvent('SNAP! 7.0s Pass Clock active.');
    };

    window.markRunHandoff = function () {
        ensureAudioCtx();
        if (!isLivePlay) return;
        currentPlayType = 'run';
        passClockRunning = false;
        passClockDeciseconds = 70;
        passExpiredHorned = false;
        playTone(740, 60, 'sine', 1);
        renderClocks();
        setLastEvent('Run / Hand-Off marked — 7s Pass Clock canceled.');
    };

    window.endPlayInBounds = async function () {
        ensureAudioCtx();
        const ev = currentPlayType === 'run' ? 'run' : 'pass_complete';
        isLivePlay = false;
        passClockRunning = false;
        passClockDeciseconds = 70;
        passExpiredHorned = false;

        playClockSeconds = 25;
        playClockRunning = false;
        playFiveSecWarned = false;
        playExpiredHorned = false;

        renderClocks();
        setLastEvent(`${ev === 'run' ? 'Run' : 'Pass Complete'} (In-Bounds) — Clock running. Tap Ball Spotted to start 25s.`);
        await postRefAction('flag_ref_event', { event: ev, advance_down: true });
        if (periodEndPending) {
            periodEndPending = false;
            await handlePeriodExpiration();
        }
    };

    window.endPlayStopped = async function () {
        ensureAudioCtx();
        const ev = currentPlayType === 'run' ? 'out_of_bounds' : 'incomplete';
        isLivePlay = false;
        passClockRunning = false;
        passClockDeciseconds = 70;
        passExpiredHorned = false;

        playClockSeconds = 25;
        playClockRunning = false;
        playFiveSecWarned = false;
        playExpiredHorned = false;

        if (gameClockSeconds <= 120 && gameClockRunning) {
            gameClockRunning = false;
            await syncClockToServer();
            setLastEvent(`${ev === 'out_of_bounds' ? 'Out of Bounds' : 'Incomplete Pass'} — Clock STOPPED (Final 2 Min).`);
        } else {
            setLastEvent(`${ev === 'out_of_bounds' ? 'Out of Bounds' : 'Incomplete Pass'} — Running clock (>2:00).`);
        }
        renderClocks();
        await postRefAction('flag_ref_event', { event: ev, advance_down: true });
        if (periodEndPending) {
            periodEndPending = false;
            await handlePeriodExpiration();
        }
    };

    window.openPenaltyPanel = function () {
        ensureAudioCtx();
        isLivePlay = false;
        passClockRunning = false;
        playClockRunning = false;
        if (gameClockRunning) {
            gameClockRunning = false;
            syncClockToServer();
        }
        const panel = document.getElementById('ref-penalty-panel');
        if (panel) panel.style.display = 'grid';
        renderClocks();
        setLastEvent('Whistle blown — All clocks stopped for flag.');
    };

    window.closePenaltyPanel = function () {
        const panel = document.getElementById('ref-penalty-panel');
        if (panel) panel.style.display = 'none';
    };

    window.applyPenalty = function (ev, yardDelta) {
        closePenaltyPanel();
        playClockSeconds = 25;
        playClockRunning = false;
        postRefAction('flag_ref_event', { event: ev, yard_delta: yardDelta });
        setLastEvent(`Flag enforced: ${ev.replace('_', ' ')} (${yardDelta ? yardDelta + ' yds' : '1st Down'}).`);
    };

    // 1-second tick for Master Game Clock & 25s Play Clock
    setInterval(() => {
        let changed = false;
        if (gameClockRunning && gameClockSeconds > 0) {
            gameClockSeconds -= 1;
            changed = true;
            if (gameClockSeconds === 120 && !twoMinWarned) {
                twoMinWarned = true;
                gameClockRunning = false;
                syncClockToServer();
                playTone(392, 400, 'sawtooth', 2, 120);
                vibrateDevice([200, 80, 200]);
                setLastEvent('2:00 WARNING — Clock auto-paused! Resumes on next SNAP.');
            }
            if (gameClockSeconds === 0 && !halfEndHorned) {
                halfEndHorned = true;
                gameClockRunning = false;
                syncClockToServer();
                playTone(220, 650, 'sawtooth', 1);
                vibrateDevice([400]);
                if (isLivePlay) {
                    periodEndPending = true;
                    setLastEvent('0:00 — Final play in progress! Half will conclude when play ends.');
                } else {
                    handlePeriodExpiration();
                }
            }
        }
        if (playClockRunning && playClockSeconds > 0) {
            playClockSeconds -= 1;
            changed = true;
            if (playClockSeconds <= 5 && playClockSeconds > 0 && !playFiveSecWarned) {
                playFiveSecWarned = true;
                playTone(880, 90, 'sine', 2, 80);
            }
            if (playClockSeconds === 0 && !playExpiredHorned) {
                playExpiredHorned = true;
                playClockRunning = false;
                playTone(220, 450, 'sawtooth', 2, 100);
                vibrateDevice([250, 80, 250]);
                setLastEvent('0s PLAY CLOCK EXPIRED — Delay of Game!');
            }
        }
        if (timeoutRunning && timeoutSeconds > 0) {
            timeoutSeconds -= 1;
            if (timeoutSeconds === 10 && !timeoutTenSecWarned) {
                timeoutTenSecWarned = true;
                playTone(880, 90, 'sine', 2, 80);
            }
            if (timeoutSeconds === 0 && !timeoutExpiredHorned) {
                timeoutExpiredHorned = true;
                timeoutRunning = false;
                playTone(260, 450, 'sawtooth', 2, 100);
                vibrateDevice([250, 80, 250]);
                setLastEvent('Timeout expired — ready for play!');
            }
            renderTimeoutBanner();
        }
        if (changed) renderClocks();
    }, 1000);

    // 100ms tick for 7.0s Pass Clock
    setInterval(() => {
        if (passClockRunning && passClockDeciseconds > 0) {
            passClockDeciseconds -= 1;
            if (passClockDeciseconds === 0 && !passExpiredHorned) {
                passExpiredHorned = true;
                passClockRunning = false;
                playTone(440, 220, 'square', 2, 70);
                vibrateDevice([150, 60, 150]);
                setLastEvent('7.0s PASS CLOCK EXPIRED — Throw Clock!');
            }
            renderClocks();
        }
    }, 100);

    // Poll live state every 5s so scorekeeper updates reflect in Ref View
    setInterval(async () => {
        try {
            const res = await fetch(REF_LIVE_URL);
            if (!res.ok) return;
            const data = await res.json();
            renderScoreStrip(data);
        } catch (err) {}
    }, 5000);

    if ('wakeLock' in navigator) {
        navigator.wakeLock.request('screen').then(() => {
            const badge = document.getElementById('ref-wake-badge');
            if (badge) badge.style.display = 'inline-flex';
        }).catch(() => {});
    }

    renderScoreStrip(refState);
    renderClocks();
})();
