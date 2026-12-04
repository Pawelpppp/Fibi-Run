'use strict';
/* =====================================================================
   Fibi Run - tablica wyników
   Domyślnie wspólny serwer (CFG.LEADERBOARD.API_URL, Azure Function
   albo dowolny REST: GET/POST /api/scores?game=fibi). Opcjonalnie Supabase
   (SUPABASE_URL + SUPABASE_ANON_KEY). Zawsze kopia w localStorage
   (klucz fibi_leaderboard). Przy błędzie sieci zapis zostaje lokalny.
   Przy starcie strony: nieblokujący GET /api/health rozgrzewa uśpione
   Azure / SQL (błędy po cichu, bez blokowania ładowania). POST: timeout
   ~20 s i jedno ponowienie przy 5xx / timeout / błędzie sieci (nie przy 4xx).
   ===================================================================== */
(function (global) {
    const STORE_KEY = 'fibi_leaderboard';
    const NICK_KEY = 'fibi_nick';

    const cfg = () => (typeof CFG !== 'undefined' && CFG.LEADERBOARD) ? CFG.LEADERBOARD : {};
    const limit = () => cfg().LIMIT || 20;
    const nickMax = () => cfg().NICK_MAX || 12;
    const scoreMax = () => cfg().SCORE_MAX || 999999;
    const timeMax = () => cfg().TIME_MAX_MS || 86400000;
    const timeMin = () => cfg().TIME_MIN_MS || 1000;

    const PL = {
        ą: 'Ą', ć: 'Ć', ę: 'Ę', ł: 'Ł', ń: 'Ń', ó: 'Ó', ś: 'Ś', ź: 'Ź', ż: 'Ż',
        Ą: 'Ą', Ć: 'Ć', Ę: 'Ę', Ł: 'Ł', Ń: 'Ń', Ó: 'Ó', Ś: 'Ś', Ź: 'Ź', Ż: 'Ż',
    };

    function sanitizeNick(raw) {
        let out = '';
        for (const ch of String(raw || '')) {
            const u = PL[ch] || ch.toUpperCase();
            if (!/[A-Z0-9 \-]/.test(u) && !PL[u]) continue;
            if (u === ' ' && (!out || out.endsWith(' '))) continue;
            out += u;
            if (out.length >= nickMax()) break;
        }
        return out.trim().slice(0, nickMax());
    }

    function formatTime(ms) {
        const s = Math.max(0, Math.floor(Number(ms) / 1000) || 0);
        const m = Math.floor(s / 60);
        return String(m).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
    }

    function sortEntries(list) {
        return list.slice().sort((a, b) => (b.score - a.score) || (a.time_ms - b.time_ms));
    }

    function validEntry(e) {
        if (!e) return null;
        const nick = sanitizeNick(e.nick);
        const score = Math.floor(Number(e.score));
        const time_ms = Math.floor(Number(e.time_ms));
        if (!nick) return null;
        if (!Number.isFinite(score) || score < 0 || score > scoreMax()) return null;
        if (!Number.isFinite(time_ms) || time_ms < 0 || time_ms > timeMax()) return null;
        return { nick, score, time_ms };
    }

    /* API wymaga time_ms >= 1000; lokalnie zostawiamy prawdziwy czas. */
    function forRemote(entry) {
        const e = validEntry(entry);
        if (!e) return null;
        return { nick: e.nick, score: e.score, time_ms: Math.max(timeMin(), e.time_ms) };
    }

    function localList() {
        try {
            const raw = JSON.parse(localStorage.getItem(STORE_KEY) || '[]');
            if (!Array.isArray(raw)) return [];
            return sortEntries(raw.map(validEntry).filter(Boolean)).slice(0, limit());
        } catch (err) { return []; }
    }

    function localSave(list) {
        try { localStorage.setItem(STORE_KEY, JSON.stringify(list.slice(0, limit()))); } catch (err) { /* prywatny tryb / brak storage */ }
    }

    function localSubmit(entry) {
        const e = validEntry(entry);
        if (!e) return localList();
        const out = sortEntries(localList().concat([e])).slice(0, limit());
        localSave(out);
        return out;
    }

    function apiEnabled() {
        return !!(cfg().API_URL || '').trim();
    }

    function supabaseEnabled() {
        const u = (cfg().SUPABASE_URL || '').trim();
        const k = (cfg().SUPABASE_ANON_KEY || '').trim();
        return !!(u && k);
    }

    function remoteEnabled() {
        return apiEnabled() || supabaseEnabled();
    }

    const DEFAULT_API_URL = 'https://fibirun-scores-a3hea0bphtf2aaer.polandcentral-01.azurewebsites.net/api/scores';
    const GAME = 'fibi';
    let postTimeoutMs = 20000;
    let warmupPromise = null;

    function apiUrl() {
        if (typeof CFG !== 'undefined' && CFG.LEADERBOARD && Object.prototype.hasOwnProperty.call(CFG.LEADERBOARD, 'API_URL')) {
            return (CFG.LEADERBOARD.API_URL || '').trim().replace(/\/$/, '');
        }
        return DEFAULT_API_URL;
    }

    function scoresUrl() {
        const base = apiUrl();
        if (!base) return '';
        return base + (base.indexOf('?') >= 0 ? '&' : '?') + 'game=' + GAME;
    }

    function healthUrl() {
        const base = apiUrl();
        if (!base) return '';
        if (/\/api\/scores\/?$/i.test(base)) return base.replace(/\/api\/scores\/?$/i, '/api/health');
        return base.replace(/\/?$/, '') + '/api/health';
    }

    function restList() {
        const url = scoresUrl();
        if (!url) return Promise.reject(new Error('api disabled'));
        return fetch(url, { headers: { Accept: 'application/json' } }).then(r => {
            if (!r.ok) throw new Error('api ' + r.status);
            return r.json();
        }).then(rows => sortEntries((Array.isArray(rows) ? rows : []).map(validEntry).filter(Boolean)));
    }

    function fetchPost(url, body, timeoutMs) {
        const ctrl = new AbortController();
        const t = setTimeout(() => ctrl.abort(), timeoutMs);
        return fetch(url, {
            method: 'POST',
            headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
            signal: ctrl.signal,
        }).finally(() => clearTimeout(t));
    }

    function retryablePostFailure(r, err) {
        if (r) return r.status >= 500;
        if (!err) return false;
        const name = err.name || '';
        if (name === 'AbortError' || name === 'TimeoutError') return true;
        if (typeof err.status === 'number' && err.status >= 400 && err.status < 500) return false;
        return true;                  // sieć / typ / inne
    }

    function restInsert(entry) {
        const e = forRemote(entry);
        if (!e) return restList();
        const url = scoresUrl();
        if (!url) return Promise.reject(new Error('api disabled'));
        const once = () => fetchPost(url, e, postTimeoutMs);
        const run = (retried) => once().then(r => {
            if (r.ok) return restList();
            if (!retried && retryablePostFailure(r, null)) return run(true);
            throw new Error('api ' + r.status);
        }, err => {
            if (!retried && retryablePostFailure(null, err)) return run(true);
            throw err;
        });
        return run(false);
    }

    /** Fire-and-forget GET /api/health — rozgrzewka Azure (cold start / uśpiony SQL). Nie blokuje ładowania. */
    function warmup() {
        if (warmupPromise) return warmupPromise;
        const url = healthUrl();
        if (!url) {
            warmupPromise = Promise.resolve(null);
            return warmupPromise;
        }
        warmupPromise = fetch(url, { headers: { Accept: 'application/json' } }).then(() => null, () => null);
        return warmupPromise;
    }

    function sbHeaders(extra) {
        const k = cfg().SUPABASE_ANON_KEY.trim();
        const h = {
            apikey: k,
            Authorization: 'Bearer ' + k,
            Accept: 'application/json',
            'Content-Type': 'application/json',
        };
        if (extra) Object.assign(h, extra);
        return h;
    }

    function sbUrl() { return cfg().SUPABASE_URL.replace(/\/$/, '') + '/rest/v1/scores'; }

    function sbList() {
        const q = sbUrl() + '?select=nick,score,time_ms,created_at&order=score.desc,time_ms.asc&limit=' + limit();
        return fetch(q, { headers: sbHeaders() }).then(r => {
            if (!r.ok) throw new Error('supabase ' + r.status);
            return r.json();
        }).then(rows => sortEntries((Array.isArray(rows) ? rows : []).map(validEntry).filter(Boolean)));
    }

    function sbInsert(entry) {
        const e = forRemote(entry);
        if (!e) return sbList();
        return fetch(sbUrl(), {
            method: 'POST',
            headers: sbHeaders({ Prefer: 'return=minimal' }),
            body: JSON.stringify(e),
        }).then(r => {
            if (!r.ok) throw new Error('supabase ' + r.status);
            return sbList();
        });
    }

    function fetchRemoteList() {
        if (apiEnabled()) return restList();
        if (supabaseEnabled()) return sbList();
        return Promise.resolve(localList());
    }

    function insertRemote(entry) {
        if (apiEnabled()) return restInsert(entry);
        if (supabaseEnabled()) return sbInsert(entry);
        return Promise.resolve(localList());
    }

    let runStartedAt = 0;

    const api = {
        sanitizeNick,
        formatTime,
        apiEnabled,
        supabaseEnabled,
        remoteEnabled,
        lastNick() {
            try { return sanitizeNick(localStorage.getItem(NICK_KEY) || ''); } catch (err) { return ''; }
        },
        rememberNick(n) {
            try { localStorage.setItem(NICK_KEY, n); } catch (err) { /* ok */ }
        },
        startRun() { runStartedAt = Date.now(); },
        elapsedMs() {
            if (!runStartedAt) runStartedAt = Date.now();
            return Math.max(0, Date.now() - runStartedAt);
        },
        startedAt() { return runStartedAt; },
        setPostTimeoutMs(ms) {
            const n = Number(ms);
            if (Number.isFinite(n) && n > 0) postTimeoutMs = n;
            return postTimeoutMs;
        },
        warmup,
        list() {
            if (!remoteEnabled()) return Promise.resolve({ rows: localList(), offline: false, remote: false });
            return fetchRemoteList()
                .then(rows => ({ rows, offline: false, remote: true }))
                .catch(() => ({ rows: localList(), offline: true, remote: false }));
        },
        submit(entry) {
            const e = validEntry(entry);
            if (!e) return api.list().then(res => Object.assign({ saved: 'none' }, res));
            api.rememberNick(e.nick);
            const localRows = localSubmit(e);
            if (!remoteEnabled()) return Promise.resolve({ rows: localRows, saved: 'local', remote: false, offline: false });
            return insertRemote(e)
                .then(rows => ({ rows, saved: 'remote', remote: true, offline: false }))
                .catch(() => ({ rows: localRows, saved: 'local', remote: false, offline: true }));
        },
    };

    global.FibiLeaderboard = api;
    warmup();                         // od razu, jeszcze zanim załaduje się game.js / Phaser
})(typeof window !== 'undefined' ? window : globalThis);
