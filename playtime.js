'use strict';
/* =====================================================================
   Fibi Run - czas gry (sesje)
   Od NEW GAME / ponownego startu po game over albo wygranej. Jeden POST
   na sesję do /api/gametime?game=fibi przy końcu gry, powrocie do menu
   albo gdy karta/strona znika. Sesje < 1 s pomijamy. Błędy po cichu.
   Ukrycie karty zamyka sesję; powrót do widocznej karty w trakcie
   rozgrywki (Intro / Play, gra jeszcze trwa) otwiera nową sesję.
   W przeciwieństwie do GoatCounter liczymy też localhost (testy mockują API).
   ===================================================================== */
(function (global) {
    const DEVICE_KEY = 'fibi_device_id';
    const DEFAULT_SCORES = 'https://fibirun-scores-a3hea0bphtf2aaer.polandcentral-01.azurewebsites.net/api/scores';
    const GAME = 'fibi';
    let sessionStart = null;
    let sent = false;

    function scoresUrl() {
        if (typeof CFG !== 'undefined' && CFG.LEADERBOARD && Object.prototype.hasOwnProperty.call(CFG.LEADERBOARD, 'API_URL')) {
            return (CFG.LEADERBOARD.API_URL || '').trim().replace(/\/$/, '');
        }
        return DEFAULT_SCORES;
    }

    function gameTimeUrl() {
        const scores = scoresUrl();
        if (!scores) return '';
        const base = /\/api\/scores\/?$/i.test(scores)
            ? scores.replace(/\/api\/scores\/?$/i, '/api/gametime')
            : scores.replace(/\/?$/, '') + '/api/gametime';
        return base + (base.indexOf('?') >= 0 ? '&' : '?') + 'game=' + GAME;
    }

    function randomId() {
        const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
        try {
            if (global.crypto && typeof global.crypto.randomUUID === 'function') {
                const id = global.crypto.randomUUID();
                if (/^[A-Za-z0-9-_]{1,64}$/.test(id)) return id;
            }
            const buf = new Uint8Array(22);
            if (global.crypto && global.crypto.getRandomValues) global.crypto.getRandomValues(buf);
            else for (let i = 0; i < buf.length; i++) buf[i] = Math.floor(Math.random() * 256);
            let out = '';
            for (let i = 0; i < buf.length; i++) out += chars[buf[i] % chars.length];
            return out;
        } catch (err) {
            return 'd' + String(Date.now());
        }
    }

    function deviceId() {
        try {
            let id = localStorage.getItem(DEVICE_KEY) || '';
            if (/^[A-Za-z0-9-_]{1,64}$/.test(id)) return id;
            id = randomId();
            localStorage.setItem(DEVICE_KEY, id);
            return id;
        } catch (err) {
            return randomId();
        }
    }

    function startSession() {
        if (sessionStart && !sent) return;
        sessionStart = new Date();
        sent = false;
    }

    function hasSession() {
        return !!(sessionStart && !sent);
    }

    function isInPlay() {
        try {
            const g = global.__arekGame;
            if (!g || !g.scene) return false;
            if (g.scene.isActive('Intro')) return true;
            if (!g.scene.isActive('Play')) return false;
            const play = g.scene.getScene('Play');
            if (!play) return true;
            if (play.runEnded || play.state === 'over' || play.state === 'final') return false;
            return true;
        } catch (err) {
            return false;
        }
    }

    function postSilent(url, text, useBeacon) {
        try {
            if (useBeacon && global.navigator && typeof navigator.sendBeacon === 'function') {
                navigator.sendBeacon(url, text);
                return;
            }
            if (typeof fetch === 'function') {
                fetch(url, {
                    method: 'POST',
                    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
                    body: text,
                    keepalive: true,
                }).then(function () { return null; }, function () { return null; });
            }
        } catch (err) { /* po cichu */ }
    }

    function endSession(opts) {
        if (!sessionStart || sent) return;
        const end = new Date();
        const raw = Math.round((end.getTime() - sessionStart.getTime()) / 1000);
        sent = true;
        const start = sessionStart;
        sessionStart = null;
        if (raw < 1) return;
        const url = gameTimeUrl();
        if (!url) return;
        const body = {
            session_start: start.toISOString(),
            session_end: end.toISOString(),
            duration_seconds: Math.min(86400, Math.max(1, raw)),
            device_id: deviceId(),
        };
        postSilent(url, JSON.stringify(body), !!(opts && opts.beacon));
    }

    function onHidden() {
        endSession({ beacon: true });
    }

    function onVisible() {
        if (isInPlay()) startSession();
    }

    function bindExit() {
        try {
            document.addEventListener('pagehide', onHidden);
            document.addEventListener('visibilitychange', function () {
                if (document.visibilityState === 'hidden') onHidden();
                else if (document.visibilityState === 'visible') onVisible();
            });
        } catch (err) { /* po cichu */ }
    }

    bindExit();

    global.FibiPlaytime = {
        startSession: startSession,
        endSession: endSession,
        hasSession: hasSession,
        deviceId: deviceId,
    };
})(typeof window !== 'undefined' ? window : globalThis);
