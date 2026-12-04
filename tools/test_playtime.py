#!/usr/bin/env python3
"""Fibi Run: czas gry — jeden POST /api/gametime?game=fibi na sesję.
Game over i ukrycie karty; sesje <1 s pomijane; brak podwójnego wysłania;
błędy po cichu. Azure (gametime, scores, health) mockowane; GoatCounter zablokowany."""
from playwright.sync_api import sync_playwright
import http.server, json, os, re, sys, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOT = '/workspace/shots'
G = "window.__arekGame"
S = G + ".scene.getScene('Play')"
errs = []
CORS = {
    'access-control-allow-origin': '*',
    'access-control-allow-headers': '*',
    'access-control-allow-methods': '*',
}
ID_RE = re.compile(r'^[A-Za-z0-9-_]{1,64}$')
ISO_RE = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$')

def noisy(t):
    return any(s in t for s in (
        'GPU stall', 'AudioContext', 'ReadPixels', 'Fullscreen', 'fullscreen',
        'Failed to load resource', 'boostHud', 'net::ERR_FAILED',
        'net::ERR_ABORTED', 'the server responded with a status of',
        'net::ERR_CONNECTION_RESET', 'net::ERR_TIMED_OUT',
    ))

def is_azure(url):
    return 'azurewebsites.net' in str(url)

def is_goat(url):
    u = str(url).lower()
    return 'goatcounter' in u or 'gc.zgo.at' in u

def serve(root):
    os.chdir(root)
    class H(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]

def fail(msg):
    errs.append(msg)
    print('ERR', msg)

def parse_body(req):
    raw = req.post_data
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8', 'replace')
    try:
        return json.loads(raw)
    except Exception:
        return {'_raw': raw}

def check_body(body, ctx):
    if not isinstance(body, dict) or '_raw' in body:
        fail(f'{ctx}: invalid JSON body {body}')
        return
    for key in ('session_start', 'session_end', 'duration_seconds', 'device_id'):
        if key not in body:
            fail(f'{ctx}: missing {key} in {body}')
            return
    if not ISO_RE.match(str(body['session_start'])) or not ISO_RE.match(str(body['session_end'])):
        fail(f'{ctx}: bad ISO timestamps {body}')
    if body['session_end'] < body['session_start']:
        fail(f'{ctx}: end before start {body}')
    d = body['duration_seconds']
    if type(d) is not int or d < 1 or d > 86400:
        fail(f'{ctx}: duration_seconds out of range: {d!r}')
    if not ID_RE.match(str(body['device_id'])):
        fail(f'{ctx}: bad device_id {body["device_id"]!r}')

def make_handler(rec, status=204):
    def handler(route):
        req = route.request
        if req.method == 'OPTIONS':
            route.fulfill(status=204, headers=CORS)
            return
        path = req.url.split('?', 1)[0]
        if path.rstrip('/').endswith('/api/gametime'):
            rec.append({
                'm': req.method, 'u': req.url,
                'ct': req.headers.get('content-type', ''),
                'body': parse_body(req),
                't': time.time(),
            })
            route.fulfill(status=status, body='{}', headers=CORS)
            return
        if path.rstrip('/').endswith('/api/health'):
            route.fulfill(status=200, content_type='application/json', headers=CORS,
                          body=json.dumps({'status': 'ok'}))
            return
        if req.method == 'GET':
            route.fulfill(status=200, content_type='application/json', headers=CORS, body='[]')
        elif req.method == 'POST':
            route.fulfill(status=201, body='{}', headers=CORS)
        else:
            route.fulfill(status=204, headers=CORS)
    return handler

def new_page(br, handler, console):
    page = br.new_page(viewport={'width': 1136, 'height': 640})
    page.route(is_goat, lambda route: route.abort())
    page.route(is_azure, handler)
    page.on('pageerror', lambda e: errs.append(f'PAGEERR {e}'))
    page.on('console', lambda m: console.append(m.type + ': ' + m.text)
            if m.type in ('error',) and not noisy(m.text) else None)
    return page

def boot_play(page, base):
    page.goto(base + '?nointro&mission=1', wait_until='domcontentloaded')
    page.wait_for_function(f"() => {G} && {G}.scene.isActive('Title')", timeout=20000)
    page.wait_for_timeout(200)
    page.keyboard.press('Space')
    page.wait_for_function(f"() => {G} && {G}.scene.isActive('Play') && window.FibiPlaytime", timeout=15000)
    page.wait_for_timeout(100)

def main():
    os.makedirs(SHOT, exist_ok=True)
    httpd, port = serve(ROOT)
    base = f'http://127.0.0.1:{port}/index.html'

    with sync_playwright() as p:
        br = p.chromium.launch(executable_path='/usr/bin/google-chrome', args=['--no-sandbox'])

        # --- 1) start -> game over: jeden POST, poprawne ciało ---
        rec, console = [], []
        page = new_page(br, make_handler(rec, 204), console)
        boot_play(page, base)
        opened = page.evaluate('() => FibiPlaytime.hasSession()')
        print('SESSION AFTER START', opened)
        if not opened:
            fail('session should be open after NEW GAME')
        page.wait_for_timeout(1200)
        page.evaluate(f"() => {{ const s = {S}; s.invuln = 0; s.gameOver(); }}")
        page.wait_for_timeout(500)
        print('GAMEOVER POSTS', rec)
        if len(rec) != 1:
            fail(f'game over should send exactly one POST, got {len(rec)}: {rec}')
        else:
            if rec[0]['m'] != 'POST':
                fail(f'expected POST, got {rec[0]}')
            if '/api/gametime' not in rec[0]['u'] or 'game=fibi' not in rec[0]['u']:
                fail(f'bad gametime URL: {rec[0]["u"]}')
            check_body(rec[0]['body'], 'gameover')
            if rec[0]['body'] and rec[0]['body'].get('duration_seconds', 0) < 1:
                fail(f'duration too small: {rec[0]["body"]}')
        still = page.evaluate('() => FibiPlaytime.hasSession()')
        if still:
            fail('session should be closed after game over')
        # drugi koniec nie wysyła jeszcze raz
        page.evaluate('() => FibiPlaytime.endSession()')
        page.wait_for_timeout(200)
        if len(rec) != 1:
            fail(f'double endSession after game over sent extra: {rec}')
        page.screenshot(path=f'{SHOT}/playtime_gameover.png')
        if console:
            errs.extend('CONSOLE ' + c for c in console)
        page.close()

        # --- 2) ukrycie karty: jeden beacon; pagehide + visibilitychange nie dublują ---
        rec2, console2 = [], []
        page = new_page(br, make_handler(rec2, 204), console2)
        boot_play(page, base)
        page.wait_for_timeout(1200)
        page.evaluate("""() => {
            document.dispatchEvent(new Event('pagehide'));
            Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.wait_for_timeout(400)
        print('HIDE POSTS', rec2)
        if len(rec2) != 1:
            fail(f'page hide should send exactly one POST, got {len(rec2)}: {rec2}')
        else:
            check_body(rec2[0]['body'], 'hide')
            if '/api/gametime' not in rec2[0]['u'] or 'game=fibi' not in rec2[0]['u']:
                fail(f'hide bad URL: {rec2[0]["u"]}')
        if console2:
            errs.extend('CONSOLEHIDE ' + c for c in console2)
        page.screenshot(path=f'{SHOT}/playtime_hide.png')
        page.close()

        # --- 3) sesja < 1 s pomijana ---
        rec3, console3 = [], []
        page = new_page(br, make_handler(rec3, 204), console3)
        boot_play(page, base)
        # kończymy od razu, bez czekania sekundy
        page.evaluate('() => FibiPlaytime.endSession()')
        page.wait_for_timeout(300)
        print('SHORT POSTS', rec3)
        if rec3:
            fail(f'session <1s should not POST, got {rec3}')
        if page.evaluate('() => FibiPlaytime.hasSession()'):
            fail('short session should still close')
        if console3:
            errs.extend('CONSOLESHORT ' + c for c in console3)
        page.close()

        # --- 4) 404 milczy; powrót do karty w trakcie gry otwiera nową sesję ---
        rec4, console4 = [], []
        page = new_page(br, make_handler(rec4, 404), console4)
        boot_play(page, base)
        page.wait_for_timeout(1200)
        page.evaluate("""() => {
            Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.wait_for_timeout(300)
        if len(rec4) != 1:
            fail(f'expected one POST before resume, got {rec4}')
        page.evaluate("""() => {
            Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.wait_for_timeout(100)
        opened = page.evaluate('() => FibiPlaytime.hasSession()')
        print('RESUME SESSION', opened, 'posts', rec4)
        if not opened:
            fail('returning to a visible tab mid-play should start a new session')
        page.wait_for_timeout(1200)
        page.evaluate("""() => {
            Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.wait_for_timeout(300)
        print('RESUME POSTS', rec4)
        if len(rec4) != 2:
            fail(f'expected second POST after resume+hide, got {len(rec4)}: {rec4}')
        else:
            check_body(rec4[1]['body'], 'resume')
            if rec4[0]['body'] and rec4[1]['body']:
                if rec4[0]['body']['device_id'] != rec4[1]['body']['device_id']:
                    fail(f'device_id should persist: {rec4[0]["body"]["device_id"]} vs {rec4[1]["body"]["device_id"]}')
        if console4:
            errs.extend('CONSOLE404 ' + c for c in console4)
        page.close()
        br.close()

    httpd.shutdown()
    print('ERRORS:', errs or 'none')
    sys.exit(1 if errs else 0)

if __name__ == '__main__':
    main()
