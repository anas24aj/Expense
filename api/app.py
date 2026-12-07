"""WSGI entry for v3: JSON API under /api, MCP at /mcp, and the built React app (web/dist) for everything else.

Modules register routes with @route. Handler: fn(req) -> body | (status, body). Raise ApiError for 4xx.
Auth levels: 'public' | 'user' (signed in) | 'member' (signed in + current household) | 'admin' (household owner/admin)
| 'device' (phone: Authorization: Bearer <device key>) | 'phone' (device key when a Bearer is sent, else 'member')."""
import importlib
import json
import mimetypes
import re
import sys
import traceback
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from api.db import DB, Scoped, new_id, now

DIST = Path(__file__).parent.parent / 'web' / 'dist'
MAX_BODY = 6 * 1024 * 1024  # statements arrive base64; Vercel caps requests at 4.5 MB anyway
MODULES = ['api.auth', 'api.households', 'api.ledger', 'api.ingest', 'api.plan', 'api.insights', 'api.flows', 'api.salary', 'api.logo', 'api.overview']
_routes = []
_loaded = []


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def route(method, pattern, auth='member'):
    rx = re.compile('^' + re.sub(r'\{(\w+)\}', r'(?P<\1>[^/]+)', pattern) + '$')

    def add(fn):
        _routes.append((method, rx, auth, fn))
        _routes.sort(key=lambda r: r[1].groups)  # once, at import: literal paths win over /{id} (stable: ties keep order)
        return fn
    return add


class Request:
    def __init__(self, environ, db):
        self.environ, self.db = environ, db
        self.method = environ['REQUEST_METHOD']
        self.path = environ.get('PATH_INFO') or '/'
        self.query = {k: v[0] for k, v in parse_qs(environ.get('QUERY_STRING', '')).items()}
        self.cookies = {k: m.value for k, m in SimpleCookie(environ.get('HTTP_COOKIE', '')).items()}
        self.params = {}
        self.headers_out = []  # extra response headers (Set-Cookie…)
        self.user = self.member = self.device = None
        self.hh = None  # Scoped for the current household
        self._json = None

    @property
    def json(self):
        if self._json is None:
            try:
                length = int(self.environ.get('CONTENT_LENGTH') or 0)
            except ValueError:
                length = 0
            if length > MAX_BODY:
                raise ApiError(413, 'request too large')
            raw = self.environ['wsgi.input'].read(length) if length else b''
            try:
                self._json = json.loads(raw or b'{}')
            except ValueError:
                raise ApiError(400, 'body must be JSON')
            if not isinstance(self._json, dict):
                raise ApiError(400, 'body must be a JSON object')
        return self._json

    def header(self, name):
        return self.environ.get('HTTP_' + name.upper().replace('-', '_'), '')

    def set_cookie(self, name, value, max_age):
        self.headers_out.append(('Set-Cookie', f'{name}={value}; Max-Age={max_age}; Path=/; HttpOnly; Secure; SameSite=Lax'))


def _load():
    if not _loaded:
        for m in MODULES:
            try:
                importlib.import_module(m)
            except ModuleNotFoundError as e:
                if e.name != m:  # a module that exists but fails to import is a real bug
                    raise
        _loaded.append(True)


def _authorize(req, level):
    from api import auth  # owned by api/auth.py: current_user, current_household, device_from_bearer
    if level == 'public':
        return
    if level == 'phone':
        level = 'device' if req.header('Authorization').startswith('Bearer ') else 'member'
    if level == 'device':
        req.device = auth.device_from_bearer(req)
        if not req.device:
            raise ApiError(401, 'unknown or revoked device key')
        req.hh = Scoped(req.db, req.device['household_id'])
        role = req.hh.one('SELECT role FROM members WHERE id = :m AND household_id = :hid AND removed_at IS NULL', m=req.device['member_id'])
        if req.method != 'GET' and (not role or role['role'] == 'viewer'):
            raise ApiError(403, 'viewers can look but not change anything')
        return
    req.user = auth.current_user(req)
    if not req.user:
        raise ApiError(401, 'sign in first')
    if level == 'user':
        return
    hid, req.member = auth.current_household(req, req.user)
    if not hid:
        raise ApiError(409, 'no household yet')
    req.hh = Scoped(req.db, hid)
    if level == 'admin' and req.member['role'] not in ('owner', 'admin'):
        raise ApiError(403, 'only the household owner or an admin can do this')
    if req.member['role'] == 'viewer' and req.method != 'GET':
        raise ApiError(403, 'viewers can look but not change anything')


def log_error(db, where, e, hh=None):
    """Keep an unhandled exception for the household admin: route, kind, message and the traceback's last 4 KB.
    Never the request body. Logging must not fail the request."""
    try:
        db.run('DELETE FROM errors WHERE at < :old', old=(datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec='seconds'))
        db.run('INSERT INTO errors (id, household_id, at, route, kind, message, trace) VALUES (:id, :h, :at, :r, :k, :m, :tb)',
               id=new_id(), h=hh and hh.hid, at=now(), r=where[:200], k=type(e).__name__, m=str(e)[:500], tb=traceback.format_exc()[-4096:])
    except Exception:
        traceback.print_exc(file=sys.stderr)


@route('GET', '/api/admin/errors', auth='admin')
def errors(req):
    """The household's last 100 unhandled errors, newest first."""
    return {'items': req.hh.run('SELECT at, route, kind, message, trace FROM errors WHERE household_id = :hid ORDER BY at DESC, id LIMIT 100')}


def _static(path):
    f = (DIST / unquote(path).lstrip('/')).resolve()  # PATH_INFO may arrive still %-encoded
    if DIST.exists() and f.is_file() and DIST.resolve() in f.parents:
        return f
    return DIST / 'index.html' if not path.startswith(('/api/', '/mcp')) else None


def _cross_site(environ):
    """A cookie-signed write sent from another site (CSRF). Browsers send Sec-Fetch-Site; older ones only Origin.
    A request with a Bearer key carries no cookie, and one with neither header is not from a browser page."""
    if environ['REQUEST_METHOD'] in ('GET', 'HEAD', 'OPTIONS') or environ.get('HTTP_AUTHORIZATION', '').startswith('Bearer '):
        return False
    site = environ.get('HTTP_SEC_FETCH_SITE')
    if site:
        return site not in ('same-origin', 'none')
    origin = environ.get('HTTP_ORIGIN')
    return bool(origin) and urlparse(origin).netloc != environ.get('HTTP_HOST')


def app(environ, start_response):
    def send(status, body, ctype='application/json', headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        start_response(f'{status} {_REASON.get(status, "OK")}', [('Content-Type', ctype), ('Content-Length', str(len(data))),
                                                                ('X-Content-Type-Options', 'nosniff'), *headers])
        return [data]

    method, path = environ['REQUEST_METHOD'], environ.get('PATH_INFO') or '/'
    if path == '/mcp' or path.startswith('/mcp/'):
        _load()
        from api import mcp
        return mcp.app(environ, start_response)
    if not path.startswith('/api/'):
        f = _static(path)
        if not f or not f.exists():
            return send(404, {'error': 'not found (is web/dist built?)'})
        ctype = mimetypes.guess_type(str(f))[0] or 'application/octet-stream'
        cache = 'public, max-age=31536000, immutable' if '/assets/' in path else 'no-cache'
        named = [('Content-Disposition', 'attachment; filename="Ledger SMS.shortcut"')] if f.suffix == '.shortcut' else []  # iOS names the imported Shortcut after the file
        return send(200, f.read_bytes(), ctype, [('Cache-Control', cache), *named])

    if _cross_site(environ):
        return send(403, {'error': 'this request came from another site'})
    _load()
    db, req = DB(), None
    try:
        req = Request(environ, db)
        allowed = False
        for m, rx, level, fn in _routes:
            hit = rx.match(path)
            if not hit:
                continue
            allowed = True
            if m != method:
                continue
            req.params = hit.groupdict()
            try:
                _authorize(req, level)
                out = fn(req)
                status, body, *ctype = out if isinstance(out, tuple) else (200, out)  # (status, bytes, content type) for files
                return send(status, body, *ctype, headers=req.headers_out)
            except ApiError as e:
                return send(e.status, {'error': e.message}, headers=req.headers_out)
        return send(405 if allowed else 404, {'error': 'method not allowed' if allowed else 'not found'})
    except Exception as e:  # never leak internals to the client; log them for Vercel and the errors table
        traceback.print_exc(file=sys.stderr)
        log_error(db, f'{method} {path}', e, req and req.hh)
        return send(500, {'error': 'something went wrong on our side'})
    finally:
        db.close()


_REASON = {200: 'OK', 201: 'Created', 204: 'No Content', 400: 'Bad Request', 401: 'Unauthorized', 403: 'Forbidden',
           404: 'Not Found', 405: 'Method Not Allowed', 409: 'Conflict', 410: 'Gone', 413: 'Payload Too Large', 422: 'Unprocessable Entity',
           429: 'Too Many Requests', 500: 'Internal Server Error'}
