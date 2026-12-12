"""Web server: public demo (/), workshop (/atelier/), API (/api/…). Run: uvicorn server.app:app

Cache rules (docs/ATELIER.md §8): HTML no-cache; /assets/* content-hashed and immutable; API no-store.
Security: strict CSP, no inline script, same-origin POST only. Sign-in is the proxy's: it sets the header AUTH_HEADER
(the account name) and the API refuses any request without it. Without AUTH_HEADER the server refuses to start, unless
PUZZLE_OPEN=1 (local development only: no sign-in at all).
Configuration (environment): PUZZLE_ORIGIN (https://your.domain), AUTH_HEADER (Remote-User behind the proxy), PUZZLE_OPEN,
PUZZLE_STORE (/data), PUZZLE_MODEL (data dir of the model), PUZZLE_WEB (built web files).
"""
import json, logging, os, sys, time

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server.workshop import Workshop

ORIGIN = os.environ.get("PUZZLE_ORIGIN", "http://localhost:8080").rstrip("/")
STORE = os.environ.get("PUZZLE_STORE", "/data")
MODEL = os.environ.get("PUZZLE_MODEL", os.path.join(ROOT, "data"))
WEB = os.environ.get("PUZZLE_WEB", os.path.join(ROOT, "server", "web-dist"))
AUTH_HEADER = os.environ.get("AUTH_HEADER", "").strip().lower()    # the header the sign-in proxy fills
OPEN = os.environ.get("PUZZLE_OPEN", "").strip() == "1"            # local development only: no sign-in at all
SECURE = ORIGIN.startswith("https://")                              # HSTS only behind HTTPS
MAX_PHOTO = 80 * 1024 * 1024    # a 200 Mpx "ultra HD" JPEG weighs 30–60 MB (Cloudflare free plan: 100 MB); stored as is,
                                # never decoded here (the recalibration decodes it at a reduced scale)
MAX_JSON = 64 * 1024
APP_VERSION = open(os.path.join(WEB, "VERSION")).read().strip() if os.path.exists(os.path.join(WEB, "VERSION")) else "dev"

CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; connect-src 'self'; "
       "font-src 'self'; manifest-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")


# ---------------------------------------------------------------- logging: one JSON line per event on stdout
class JsonFormatter(logging.Formatter):
    SKIP = set(vars(logging.makeLogRecord({})))

    def format(self, r):
        d = dict(t=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(r.created)), level=r.levelname.lower(), msg=r.getMessage())
        d.update({k: v for k, v in vars(r).items() if k not in self.SKIP and k not in ("message", "asctime")})
        if r.exc_info:
            d["exc"] = self.formatException(r.exc_info)
        return json.dumps(d, ensure_ascii=False, default=str)


_h = logging.StreamHandler(sys.stdout)
_h.setFormatter(JsonFormatter())
log = logging.getLogger("puzzle")
log.handlers[:] = [_h]
log.setLevel(logging.INFO)
log.propagate = False

if not AUTH_HEADER and not OPEN:
    # Fail closed: a production overlay that forgets or misspells AUTH_HEADER must stop here, not open the workshop.
    log.critical("AUTH_HEADER is not set: set it to the header the sign-in proxy fills (Remote-User), "
                 "or PUZZLE_OPEN=1 for local development", extra=dict(ev="config"))
    raise SystemExit(1)

workshop = Workshop(MODEL, STORE, APP_VERSION)


# ---------------------------------------------------------------- helpers
def api(data, status=200):
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def session(request):
    """The account the proxy signed in (header AUTH_HEADER), or None; "local" when the workshop is open (PUZZLE_OPEN=1
    and no AUTH_HEADER: local development). Checked in each handler, so it follows the route the router found, never
    the text of the address."""
    if AUTH_HEADER:
        return request.headers.get(AUTH_HEADER) or None
    return "local" if OPEN else None


class TooLarge(ValueError):
    pass


async def read_capped(request, limit):
    """The request body, read chunk by chunk and abandoned beyond `limit` bytes: an oversized body (announced or
    chunked) never sits in memory. The Guard middleware already refuses an announced Content-Length above the limit."""
    if int(request.headers.get("content-length") or 0) > limit:
        raise TooLarge("too large")
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise TooLarge("too large")
    return bytes(buf)


async def body_json(request):
    return json.loads(await read_capped(request, MAX_JSON) or b"{}")


def page(name):
    async def handler(request):
        return FileResponse(os.path.join(WEB, name, "index.html"), headers={"Cache-Control": "no-cache"},
                            media_type="text/html; charset=utf-8")
    return handler


# ---------------------------------------------------------------- static
async def asset(request):
    name = request.path_params["name"]
    path = os.path.join(WEB, "assets", name)
    if "/" in name or name.startswith(".") or not os.path.isfile(path):
        return PlainTextResponse("not found", 404, headers={"Cache-Control": "no-store"})
    return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"})


async def manifest(request):
    return FileResponse(os.path.join(WEB, "atelier", "manifest.webmanifest"), media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


async def robots(request):
    return PlainTextResponse("User-agent: *\nDisallow: /atelier/\nDisallow: /api/\n", headers={"Cache-Control": "no-cache"})


async def atelier_redirect(request):
    return RedirectResponse("/atelier/", 308)


# ---------------------------------------------------------------- API
async def health(request):
    return api(dict(ok=True, status=workshop.status, app_version=APP_VERSION))


async def me(request):
    return api(dict(logged=bool(session(request)), app_version=APP_VERSION))


async def state(request):
    if not session(request):
        return api(dict(error="login"), 401)
    return api(workshop.state())


async def answer(request):
    if not session(request):
        return api(dict(error="login"), 401)
    try:
        d = await body_json(request)
        args = (str(d["event_id"])[:64], str(d["proposal_id"])[:64], str(d["verdict"]), d.get("rotation"), d.get("device"))
    except (ValueError, KeyError):
        return api(dict(error="bad_request"), 400)
    status, payload = await run_in_threadpool(workshop.answer, *args)
    return api(payload, status)


async def undo(request):
    if not session(request):
        return api(dict(error="login"), 401)
    try:
        d = await body_json(request)
        args = (str(d["event_id"])[:64], int(d["target"]), d.get("device"))
    except (ValueError, KeyError, TypeError):
        return api(dict(error="bad_request"), 400)
    status, payload = await run_in_threadpool(workshop.undo, *args)
    return api(payload, status)


async def placed(request):
    if not session(request):
        return api(dict(error="login"), 401)
    status, payload = await run_in_threadpool(workshop.placed_list)
    return api(payload, status)


async def remove(request):
    if not session(request):
        return api(dict(error="login"), 401)
    try:
        d = await body_json(request)
        args = (str(d["event_id"])[:64], int(d["target"]), str(d["reason"]), d.get("device"))
    except (ValueError, KeyError, TypeError):
        return api(dict(error="bad_request"), 400)
    status, payload = await run_in_threadpool(workshop.remove, *args)
    return api(payload, status)


async def lift(request):
    if not session(request):
        return api(dict(error="login"), 401)
    try:
        d = await body_json(request)
        args = (str(d["event_id"])[:64], d.get("device"))
    except (ValueError, KeyError, TypeError):
        return api(dict(error="bad_request"), 400)
    status, payload = await run_in_threadpool(workshop.lift, *args)
    return api(payload, status)


async def manual(request):
    if not session(request):
        return api(dict(error="login"), 401)
    try:
        d = await body_json(request)
        rot = d.get("rotation")
        args = (str(d["event_id"])[:64], str(d["cell"])[:16], str(d["piece"])[:8], None if rot is None else int(rot), d.get("device"))
    except (ValueError, KeyError, TypeError):
        return api(dict(error="bad_request"), 400)
    status, payload = await run_in_threadpool(workshop.manual, *args)
    return api(payload, status)


async def photo(request):
    if not session(request):
        return api(dict(error="login"), 401)
    try:
        data = await read_capped(request, MAX_PHOTO)
    except TooLarge:
        log.warning("photo refused", extra=dict(ev="photo_refused", why="too_large"))
        return api(dict(error="too_large"), 413)
    if not data.startswith(b"\xff\xd8\xff"):
        log.warning("photo refused", extra=dict(ev="photo_refused", why="not_jpeg", head=data[:4].hex()))
        return api(dict(error="not_jpeg"), 415)
    status, payload = await run_in_threadpool(workshop.photo, data, request.headers.get("x-device"))
    return api(payload, status)


_client_logs = []


async def client_log(request):
    now = time.time()
    _client_logs[:] = [t for t in _client_logs if now - t < 60]
    if len(_client_logs) >= 30:
        return api(dict(ok=False), 429)
    _client_logs.append(now)
    try:
        d = await body_json(request)
    except ValueError:
        return api(dict(ok=False), 400)
    log.warning("browser error", extra=dict(ev="client_error", message=str(d.get("message", ""))[:300],
                                            where=str(d.get("where", ""))[:200], page=str(d.get("page", ""))[:80]))
    return api(dict(ok=True))


async def diag(request):
    if not session(request):
        return api(dict(error="login"), 401)
    return api(workshop.diag())


# ---------------------------------------------------------------- middleware: headers, same-origin POST, access log
class Guard(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        t = time.time()
        if request.method not in ("GET", "HEAD", "POST"):
            return PlainTextResponse("method not allowed", 405)
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin.rstrip("/") != ORIGIN:
                log.warning("cross-origin post refused", extra=dict(ev="origin_refused", origin=origin[:80]))
                return api(dict(error="origin"), 403)
            limit = MAX_PHOTO if request.url.path == "/api/photo" else MAX_JSON
            try:
                too_large = int(request.headers.get("content-length") or 0) > limit
            except ValueError:
                too_large = True
            if too_large:                                   # refused before anything is read (logged: a phone shows it briefly)
                log.warning("request too large", extra=dict(ev="too_large", path=request.url.path,
                                                            length=request.headers.get("content-length", "")[:20]))
                return api(dict(error="too_large"), 413)
        resp: Response = await call_next(request)
        h = resp.headers
        h.setdefault("Cache-Control", "no-store")
        h["Content-Security-Policy"] = CSP
        h["X-Content-Type-Options"] = "nosniff"
        h["Referrer-Policy"] = "same-origin"
        h["X-Frame-Options"] = "DENY"
        h["Permissions-Policy"] = "geolocation=(), microphone=(), camera=(), payment=()"
        h["X-App-Version"] = APP_VERSION
        if SECURE:
            h["Strict-Transport-Security"] = "max-age=31536000"
        if request.url.path.startswith(("/atelier", "/api")):
            h["X-Robots-Tag"] = "noindex, nofollow"
        if not request.url.path.startswith(("/assets/", "/api/health")):
            log.info("request", extra=dict(ev="http", method=request.method, path=request.url.path, status=resp.status_code,
                                           ms=round(1000 * (time.time() - t))))
        return resp


app = Starlette(routes=[
    Route("/", page("demo")),
    Route("/atelier", atelier_redirect),
    Route("/atelier/", page("atelier")),
    Route("/atelier/manifest.webmanifest", manifest),
    Route("/assets/{name}", asset),
    Route("/robots.txt", robots),
    Route("/api/health", health),
    Route("/api/me", me),
    Route("/api/state", state),
    Route("/api/answer", answer, methods=["POST"]),
    Route("/api/undo", undo, methods=["POST"]),
    Route("/api/placed", placed),
    Route("/api/remove", remove, methods=["POST"]),
    Route("/api/manual", manual, methods=["POST"]),
    Route("/api/lift", lift, methods=["POST"]),
    Route("/api/photo", photo, methods=["POST"]),
    Route("/api/client-log", client_log, methods=["POST"]),
    Route("/api/diag", diag),
], middleware=[Middleware(Guard)])
