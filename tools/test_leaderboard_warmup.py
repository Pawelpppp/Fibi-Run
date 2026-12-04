#!/usr/bin/env python3
"""Fibi Run: rozgrzewka GET /api/health nie blokuje menu; 503/500 milczy;
POST retruje raz przy 5xx i timeout, nie przy 4xx. GET/POST wyników z ?game=fibi.
Azure /api/health i /api/scores są mockowane; GoatCounter zablokowany."""
from playwright.sync_api import sync_playwright
import http.server, json, os, sys, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOT = '/workspace/shots'
G = "window.__arekGame"
errs = []
CORS = {
    'access-control-allow-origin': '*',
    'access-control-allow-headers': '*',
    'access-control-allow-methods': '*',
}

# współdzielone z lokalnym serwerem (test AbortController, nie Azure)
local_posts = []
local_lock = threading.Lock()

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

class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cors(self, status, body=b'', ctype=None):
        self.send_response(status)
        self.send_header('access-control-allow-origin', '*')
        self.send_header('access-control-allow-headers', '*')
        self.send_header('access-control-allow-methods', '*')
        if ctype:
            self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_OPTIONS(self):
        if self.path.startswith('/api/'):
            self._cors(204)
            return
        self.send_error(404)

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        if path == '/api/health':
            self._cors(200, b'{"status":"ok"}', 'application/json')
            return
        if path == '/api/scores':
            body = json.dumps([{'nick': 'RETRY', 'score': 42, 'time_ms': 2000}]).encode()
            self._cors(200, body, 'application/json')
            return
        super().do_GET()

    def do_POST(self):
        path = self.path.split('?', 1)[0]
        if path == '/api/scores':
            n = int(self.headers.get('Content-Length', 0) or 0)
            self.rfile.read(n)
            with local_lock:
                local_posts.append({'u': self.path, 't': time.time()})
                seq = len(local_posts)
            if seq == 1:
                time.sleep(0.8)
            self._cors(201, b'{}', 'application/json')
            return
        self.send_error(404)

def serve(root):
    os.chdir(root)
    httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]

def fail(msg):
    errs.append(msg)
    print('ERR', msg)

def new_page(br, handler, console):
    page = br.new_page(viewport={'width': 1136, 'height': 640})
    page.route(is_goat, lambda route: route.abort())
    page.route(is_azure, handler)
    page.on('pageerror', lambda e: errs.append(f'PAGEERR {e}'))
    page.on('console', lambda m: console.append(m.type + ': ' + m.text)
            if m.type in ('error',) and not noisy(m.text) else None)
    return page

def fulfill_json(route, status, obj):
    route.fulfill(status=status, content_type='application/json', headers=CORS,
                  body=obj if isinstance(obj, (bytes, str)) else json.dumps(obj))

def main():
    os.makedirs(SHOT, exist_ok=True)
    httpd, port = serve(ROOT)
    base = f'http://127.0.0.1:{port}/index.html'
    rows = [{'nick': 'TESTBOT', 'score': 1234, 'time_ms': 5000}]

    with sync_playwright() as p:
        br = p.chromium.launch(executable_path='/usr/bin/google-chrome', args=['--no-sandbox'])

        # --- 1) /api/health na starcie, nie blokuje menu, bez GET /api/scores ---
        rec, console = [], []
        t0 = time.time()

        def h1(route):
            req = route.request
            if req.method == 'OPTIONS':
                route.fulfill(status=204, headers=CORS)
                return
            rec.append({'m': req.method, 'u': req.url, 't': time.time() - t0})
            path = req.url.split('?', 1)[0]
            if path.rstrip('/').endswith('/api/health'):
                fulfill_json(route, 200, {'status': 'ok'})
                return
            if req.method == 'GET':
                fulfill_json(route, 200, rows)
            elif req.method == 'POST':
                route.fulfill(status=201, body='{}', headers=CORS)
            else:
                route.fulfill(status=204, headers=CORS)

        page = new_page(br, h1, console)
        page.goto(base + '?nointro', wait_until='domcontentloaded')
        # menu musi wstać niezależnie od health (fetch jest fire-and-forget, nic nie await-ujemy w boot)
        page.wait_for_function(f"() => {G} && {G}.scene.isActive('Title')", timeout=20000)
        title_at = time.time() - t0
        print('TITLE_AT', round(title_at, 3), 'reqs', rec)
        if not any('/api/health' in r['u'] for r in rec):
            page.wait_for_timeout(800)
        health_urls = [r for r in rec if '/api/health' in r['u']]
        scores_urls = [r for r in rec if '/api/scores' in r['u']]
        print('HEALTH URLS', health_urls, 'SCORES AT LOAD', scores_urls)
        if not health_urls:
            fail('no warmup GET /api/health at load')
        elif health_urls[0]['t'] > title_at:
            fail(f'health GET started after Title ({health_urls[0]["t"]:.2f}s > {title_at:.2f}s) — should fire at load')
        if not health_urls:
            fail('no /api/health request recorded')
        elif '/api/scores' in health_urls[0]:
            fail(f'warmup should be /api/health, got {health_urls[0]}')
        if scores_urls:
            fail(f'warmup must not GET /api/scores, got {scores_urls}')
        page.screenshot(path=f'{SHOT}/lb_health_warmup.png')
        if console:
            errs.extend('CONSOLE ' + c for c in console)
        page.close()

        # --- 2) health 503 milczy, menu działa; otwarcie WYNIKI robi GET ?game=fibi ---
        rec2, console2 = [], []

        def h2(route):
            req = route.request
            if req.method == 'OPTIONS':
                route.fulfill(status=204, headers=CORS)
                return
            rec2.append({'m': req.method, 'u': req.url})
            path = req.url.split('?', 1)[0]
            if path.rstrip('/').endswith('/api/health'):
                fulfill_json(route, 503, {'status': 'error'})
            elif req.method == 'GET':
                fulfill_json(route, 200, rows)
            else:
                route.fulfill(status=204, headers=CORS)

        page = new_page(br, h2, console2)
        page.goto(base + '?nointro', wait_until='domcontentloaded')
        page.wait_for_function(f"() => {G} && {G}.scene.isActive('Title')", timeout=20000)
        page.wait_for_timeout(500)
        print('HEALTH503', rec2)
        if not any('/api/health' in r['u'] for r in rec2):
            fail('503 case: no warmup GET /api/health')
        if console2:
            errs.extend('CONSOLE503 ' + c for c in console2)
        # tablica i tak pobiera wyniki osobno
        page.evaluate(f"""() => {{
            const t = {G}.scene.getScene('Title');
            t.scene.pause();
            t.scene.launch('Board', {{ mode: 'view', from: 'Title' }});
        }}""")
        page.wait_for_function(f"() => {G} && {G}.scene.isActive('Board')", timeout=8000)
        page.wait_for_timeout(600)
        score_gets = [r for r in rec2 if r['m'] == 'GET' and '/api/scores' in r['u']]
        print('BOARD SCORE GETS', score_gets)
        if not score_gets:
            fail('opening WYNIKI should GET /api/scores')
        elif 'game=fibi' not in score_gets[0]['u']:
            fail(f'scores GET missing game=fibi: {score_gets[0]["u"]}')
        labels = page.evaluate(f"""() => {{
            const s = {G}.scene.getScene('Board');
            return s.children.list.filter(c => c._str).map(c => c._str);
        }}""")
        print('BOARD LABELS', labels)
        if 'TESTBOT' not in ' '.join(labels):
            fail(f'board did not show scores GET data: {labels}')
        page.screenshot(path=f'{SHOT}/lb_health503.png')
        page.close()

        # --- 3) POST retry: 500 (Azure mock), timeout (lokalny serwer + hook 200 ms), 400 ---
        rec3, console3, posts = [], [], []
        mode = {'v': 'ok'}

        def h3(route):
            req = route.request
            if req.method == 'OPTIONS':
                route.fulfill(status=204, headers=CORS)
                return
            rec3.append({'m': req.method, 'u': req.url})
            path = req.url.split('?', 1)[0]
            if path.rstrip('/').endswith('/api/health'):
                fulfill_json(route, 200, {'status': 'ok'})
                return
            if req.method == 'GET':
                fulfill_json(route, 200, rows)
                return
            if req.method == 'POST':
                posts.append({'mode': mode['v'], 't': time.time(), 'u': req.url})
                n = sum(1 for p in posts if p['mode'] == mode['v'])
                if mode['v'] == '500':
                    if n == 1:
                        route.fulfill(status=500, body='err', headers=CORS)
                    else:
                        route.fulfill(status=201, body='{}', headers=CORS)
                elif mode['v'] == '400':
                    route.fulfill(status=400, body='bad', headers=CORS)
                else:
                    route.fulfill(status=201, body='{}', headers=CORS)
                return
            route.fulfill(status=204, headers=CORS)

        page = new_page(br, h3, console3)
        page.goto(base + '?nointro', wait_until='domcontentloaded')
        page.wait_for_function(f"() => {G} && {G}.scene.isActive('Title') && window.FibiLeaderboard", timeout=20000)
        page.wait_for_timeout(400)

        def submit():
            return page.evaluate("""async () => {
                return await FibiLeaderboard.submit({ nick: 'RETRY', score: 42, time_ms: 2000 });
            }""")

        mode['v'] = '500'
        res500 = submit()
        n500 = sum(1 for p in posts if p['mode'] == '500')
        print('POST500', n500, res500)
        if n500 != 2:
            fail(f'POST after 500 should retry once, got {n500} posts')
        if not res500 or res500.get('saved') != 'remote':
            fail(f'POST 500 retry should eventually save remote: {res500}')
        if posts and 'game=fibi' not in posts[-1]['u']:
            fail(f'POST missing game=fibi: {posts[-1]["u"]}')

        # prawdziwy timeout AbortController: POST na lokalny serwer (pierwszy wisi 0.8 s)
        local_posts.clear()
        resT = page.evaluate("""async () => {
            CFG.LEADERBOARD.API_URL = location.origin + '/api/scores';
            FibiLeaderboard.setPostTimeoutMs(200);
            const res = await FibiLeaderboard.submit({ nick: 'RETRY', score: 42, time_ms: 2000 });
            FibiLeaderboard.setPostTimeoutMs(20000);
            return res;
        }""")
        print('POSTTIMEOUT', len(local_posts), resT, local_posts)
        if len(local_posts) != 2:
            fail(f'POST after timeout should retry once, got {len(local_posts)} local posts')
        if not resT or resT.get('saved') != 'remote':
            fail(f'POST timeout retry should eventually save remote: {resT}')
        if local_posts and 'game=fibi' not in local_posts[-1]['u']:
            fail(f'local POST missing game=fibi: {local_posts[-1]["u"]}')

        mode['v'] = '400'
        # wracamy na Azure URL, żeby 400 szło przez mock Playwright (nie lokalny serwer)
        page.evaluate("""() => {
            CFG.LEADERBOARD.API_URL = 'https://fibirun-scores-a3hea0bphtf2aaer.polandcentral-01.azurewebsites.net/api/scores';
        }""")
        res4 = submit()
        n4 = sum(1 for p in posts if p['mode'] == '400')
        print('POST400', n4, res4)
        if n4 != 1:
            fail(f'POST 400 must not retry, got {n4} posts')
        if not res4 or res4.get('saved') == 'remote':
            fail(f'POST 400 should fall back to local/offline: {res4}')

        if console3:
            errs.extend('CONSOLEPOST ' + c for c in console3)
        page.close()
        br.close()

    httpd.shutdown()
    print('ERRORS:', errs or 'none')
    sys.exit(1 if errs else 0)

if __name__ == '__main__':
    main()
