"""Serve the owner-only Telegram dashboard on a dedicated loopback listener."""
import hmac
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qsl, urlsplit


BASE_PATH = '/budugu/'
ASSETS = {
    '': ('index.html', 'text/html; charset=utf-8'),
    'dashboard.css': ('dashboard.css', 'text/css; charset=utf-8'),
    'dashboard.js': ('dashboard.js', 'text/javascript; charset=utf-8'),
    'ubuntu-mono-regular.woff2': ('ubuntu-mono-regular.woff2', 'font/woff2'),
    'ubuntu-mono-bold.woff2': ('ubuntu-mono-bold.woff2', 'font/woff2'),
    'ubuntu-mono-license.txt': ('ubuntu-mono-license.txt', 'text/plain; charset=utf-8'),
}
MAX_REQUEST = 8192
AUTH_LIFETIME = 3600


def validate_url(url):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme == 'https' and parsed.hostname and not parsed.username
                and parsed.path == BASE_PATH and not parsed.query and not parsed.fragment):
            return url
    except ValueError:
        pass
    raise ValueError('Set BUDUGU_MINIAPP_URL to an HTTPS URL ending in /budugu/.')


def validate_launch(init_data, bot_token, owner, *, now=None):
    """Validate Telegram's signed initData and the paired owner's identity."""
    if not init_data or len(init_data) > MAX_REQUEST or type(owner) is not int or owner <= 0:
        return False
    try:
        fields = parse_qsl(init_data, strict_parsing=True, max_num_fields=32, errors='strict')
        values = dict(fields)
        if len(values) != len(fields):
            return False
        supplied = values.pop('hash')
        if not re.fullmatch(r'[a-f0-9]{64}', supplied):
            return False
        check = '\n'.join(f'{key}={value}' for key, value in sorted(values.items()))
        secret = hmac.digest(b'WebAppData', bot_token.encode(), 'sha256')
        expected = hmac.digest(secret, check.encode(), 'sha256').hex()
        if not hmac.compare_digest(expected, supplied):
            return False
        user = json.loads(values['user'])
        age = (time.time() if now is None else now) - int(values['auth_date'])
        return -30 <= age <= AUTH_LIFETIME and type(user['id']) is int and user['id'] == owner
    except (KeyError, ValueError, TypeError, UnicodeError):
        return False


class MiniAppServer(ThreadingHTTPServer):
    def __init__(self, port, token, owner, request_ledger):
        super().__init__(('127.0.0.1', port), DashboardHandler)
        self.token = token
        self.owner = owner
        self.request_ledger = request_ledger
        root = Path(__file__).with_name('miniapp_assets')
        self.assets = {BASE_PATH + path: ((root / filename).read_bytes(), mime)
                       for path, (filename, mime) in ASSETS.items()}

    def start(self):
        Thread(target=self.serve_forever, daemon=True).start()


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def respond(self, status, data, mime='application/json'):
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self' https://telegram.org; "
                         "style-src 'self' 'unsafe-inline'; font-src 'self'; connect-src 'self'; img-src 'self' data:; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors https://web.telegram.org")
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == BASE_PATH[:-1]:
            self.send_response(308)
            self.send_header('Location', BASE_PATH)
            self.end_headers()
        elif path in self.server.assets:
            body, mime = self.server.assets[path]
            self.respond(200, body, mime)
        else:
            self.respond(404, {'error': 'Unknown dashboard page.'})

    def do_POST(self):
        if self.path != BASE_PATH + 'api':
            self.respond(404, {'error': 'Unknown dashboard endpoint.'})
            return
        credentials = self.headers.get('Authorization', '')
        if not credentials.startswith('tma ') or not validate_launch(
            credentials[4:], self.server.token, self.server.owner
        ):
            self.respond(401, {'error': 'Open Budugu again from your paired Telegram account.'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_REQUEST or self.headers.get_content_type() != 'application/json':
                raise ValueError()
            self.connection.settimeout(10)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError()
        except (ValueError, UnicodeError, OSError):
            self.respond(400, {'error': 'Invalid dashboard request.'})
            return
        status, result = self.server.request_ledger({
            'method': 'dashboard', 'owner': self.server.owner, 'dashboard': body,
        })
        self.respond(400 if status == 200 and 'error' in result else status, result)
