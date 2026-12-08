"""IF/GO web adapter: a JSON API for the browser UI, on top of the same engine.

Run:  python -m ifgo.web              -> http://127.0.0.1:8000
      python -m ifgo.web --port 8080 --quiet
      PORT=8080 IFGO_ALLOWED_HOSTS=ifgo.example.com python -m ifgo.web   (hosting: binds 0.0.0.0)

IFGO_ALLOWED_HOSTS: public host name(s), comma separated, or * for any host.
Unset = localhost only, so laptop behaviour is unchanged.

Like server.py, this file is a thin layer with no business logic: every route
calls exactly one engine function. It reuses server.py's database connection
and lock, so the web UI and an MCP client (still served at /mcp, in the same
process) can never write to the database at the same time.

If the frontend has been built (frontend/dist exists), it is served at /.
During frontend development, run `npm run dev` instead; Vite forwards /api here.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path

from mcp.server.transport_security import TransportSecuritySettings
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

from . import engine
from .db import rows
from .seed import seed
from .server import _conn, _lock, mcp

FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
log = logging.getLogger("ifgo.web")


def allowed_hosts() -> set[str]:
    """Extra host names from IFGO_ALLOWED_HOSTS ('*' = any host)."""
    raw = os.environ.get("IFGO_ALLOWED_HOSTS", "")
    return {h.strip().lower().removeprefix("https://").removeprefix("http://").rstrip("/")
            for h in raw.split(",") if h.strip()}


def host_allowed(host_header: str) -> bool:
    extra = allowed_hosts()
    if "*" in extra:
        return True
    host = host_header.lower()
    bare = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return bare in LOCAL_HOSTS or bare in extra or host in extra


def transport_security() -> TransportSecuritySettings:
    """The same host list for the MCP endpoint (DNS-rebinding protection stays on unless '*')."""
    extra = allowed_hosts()
    if "*" in extra:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    hosts = sorted(LOCAL_HOSTS | extra)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts + [f"{h}:*" for h in hosts],
        allowed_origins=[f"{scheme}://{h}{port}" for h in hosts for scheme in ("http", "https") for port in ("", ":*")])


# ------------------------------------------------------------------ plumbing
def _locked(fn, *args, **kwargs):
    # Same rule as server._wrap: one database operation at a time.
    with _lock:
        try:
            return fn(_conn, *args, **kwargs)
        finally:
            if _conn.in_transaction:
                _conn.execute("ROLLBACK")


async def call(fn, *args, **kwargs):
    # Engine functions are synchronous (sqlite3). Running them in a worker
    # thread keeps the async web server free to handle other requests.
    return await run_in_threadpool(_locked, fn, *args, **kwargs)


async def body(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("request body must be a JSON object")
    return data


def _guard(request: Request) -> JSONResponse | None:
    """Cheap protection for a server with no login, bound to localhost.

    * Host check: blocks "DNS rebinding", where a malicious website makes your
      browser talk to 127.0.0.1 under its own domain name.
    * POSTs must be JSON: a browser cannot send Content-Type application/json
      to another origin without a CORS preflight, which this server never
      approves, so other websites cannot trigger actions (CSRF).
    """
    if not host_allowed(request.headers.get("host", "")):
        return JSONResponse({"error": "Forbidden host. Set IFGO_ALLOWED_HOSTS to serve this domain."}, status_code=403)
    if request.method == "POST" and not request.headers.get("content-type", "").startswith("application/json"):
        return JSONResponse({"error": "POST requests must send Content-Type: application/json."}, status_code=415)
    return None


def api(path: str, methods: tuple[str, ...] = ("GET",)):
    """Register a JSON route and translate errors into HTTP status codes."""
    def register(handler):
        async def endpoint(request: Request):
            if blocked := _guard(request):
                return blocked
            try:
                return JSONResponse(await handler(request))
            except engine.IfGoError as e:         # domain error: bad id, sold out, ...
                return JSONResponse({"error": str(e)}, status_code=400)
            except KeyError as e:                 # missing field in the request body
                return JSONResponse({"error": f"Missing field: {e.args[0]}"}, status_code=400)
            except (TypeError, ValueError) as e:  # malformed JSON, bad date, wrong type
                return JSONResponse({"error": f"Invalid input: {e}"}, status_code=400)
            except Exception as e:                # never leak a traceback to the client
                log.exception("API %s failed", path)
                return JSONResponse({"error": f"Server error ({type(e).__name__}). Nothing was charged."},
                                    status_code=500)

        mcp.custom_route(path, methods=list(methods), include_in_schema=False)(endpoint)
        return handler
    return register


def _opt(value):
    return value or None


# --------------------------------------------------------------- read routes
@api("/api/status")
async def get_status(request):
    return await call(engine.status)


@api("/api/plan")
async def get_plan(request):
    # log=False: just looking at the plan must not add rows to the decision log.
    return await call(engine.evaluate_portfolio, log=False)


@api("/api/trips")
async def list_trips(request):
    # Full trip rows (status() leaves out origin/destination/cap). Read-only.
    return await call(lambda c: rows(c.execute("SELECT * FROM trips ORDER BY start_date")))


@api("/api/catalog")
async def get_catalog(request):
    # Every inventory item, including sold-out ones, so the UI can describe
    # what a booking refers to. Read-only.
    return await call(lambda c: rows(c.execute("SELECT * FROM inventory ORDER BY kind, depart_date, price")))


@api("/api/inventory")
async def get_inventory(request):
    q = request.query_params
    return await call(engine.search_inventory, _opt(q.get("destination")), _opt(q.get("origin")),
                      _opt(q.get("on_date")), _opt(q.get("kind")), q.get("refundable_only") in ("1", "true"))


@api("/api/trips/{trip_id}")
async def get_trip(request):
    return await call(engine.explain, request.path_params["trip_id"], limit=10)


@api("/api/approvals")
async def get_approvals(request):
    return await call(engine.list_pending)


@api("/api/ledger")
async def get_ledger(request):
    return await call(engine.ledger, _opt(request.query_params.get("trip_id")))


@api("/api/reconcile")
async def get_reconcile(request):
    return await call(engine.reconcile)


# -------------------------------------------------------------- write routes
@api("/api/plan/replan", ("POST",))
async def replan(request):
    return await call(engine.evaluate_portfolio, log=True)


@api("/api/trips", ("POST",))
async def create_trip(request):
    b = await body(request)
    return await call(engine.create_trip, b["title"], b["origin"], b["destination"], b["start_date"],
                      b["end_date"], float(b["budget_cap"]), int(b["priority"]),
                      _opt(b.get("condition_event")), _opt(b.get("condition_description")),
                      float(b.get("likelihood", 0.5)), bool(b.get("needs_hotel", True)), b.get("notes", ""))


@api("/api/events/{key}", ("POST",))
async def set_event(request):
    b = await body(request)
    return await call(engine.set_event_status, request.path_params["key"], b["status"])


@api("/api/budget", ("POST",))
async def set_budget(request):
    b = await body(request)
    return await call(engine.set_total_budget, float(b["amount"]))


@api("/api/requests/booking", ("POST",))
async def request_booking(request):
    b = await body(request)
    return await call(engine.request_booking, b["trip_id"], b.get("inventory_ids"), b.get("package", "recommended"))


@api("/api/requests/cancellation", ("POST",))
async def request_cancellation(request):
    b = await body(request)
    return await call(engine.request_cancellation, _opt(b.get("trip_id")), _opt(b.get("booking_id")))


@api("/api/requests/modification", ("POST",))
async def request_modification(request):
    b = await body(request)
    return await call(engine.request_modification, b["booking_id"], b["new_inventory_id"])


@api("/api/approvals/{token}/approve", ("POST",))
async def approve(request):
    return await call(engine.approve_action, request.path_params["token"])


@api("/api/approvals/{token}/reject", ("POST",))
async def reject(request):
    return await call(engine.reject_action, request.path_params["token"])


@api("/api/demo/reset", ("POST",))
async def reset_demo(request):
    scenario = (await body(request)).get("scenario", "student_demo")

    def _reset(conn):
        seed(conn, force=True, scenario=scenario)
        return engine.status(conn)
    return await call(_reset)


@api("/api/trips/{trip_id}/summary")
async def get_trip_summary(request):
    return await call(engine.trip_summary, request.path_params["trip_id"])


async def healthz(request):
    return JSONResponse({"ok": True, "service": "ifgo", "mcp": "/mcp"})


# ----------------------------------------------------------------------- app
def create_app():
    # MCP at /mcp + the /api routes above. Stateless: a restart never breaks a connected assistant.
    app = mcp.streamable_http_app(stateless_http=True, transport_security=transport_security())
    app.router.add_route("/healthz", healthz)
    if FRONTEND_DIST.is_dir():
        app.router.routes.append(Mount("/", app=StaticFiles(directory=FRONTEND_DIST, html=True), name="ui"))
    else:
        async def no_ui(request):
            return PlainTextResponse("IF/GO API is running. Build the UI with: cd frontend && npm install && npm run build\n"
                                     "or run it in dev mode with: npm run dev")
        app.router.add_route("/", no_ui)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="IF/GO web UI + API (+ MCP at /mcp)")
    parser.add_argument("--port", type=int, default=None, help="default: $PORT, else 8000")
    parser.add_argument("--host", default=None, help="default: 0.0.0.0 when $PORT is set, else 127.0.0.1")
    parser.add_argument("--quiet", action="store_true", help="hide request logs")
    args = parser.parse_args()

    import uvicorn

    env_port = os.environ.get("PORT")
    port = args.port or int(env_port or 8000)
    host = args.host or ("0.0.0.0" if env_port else "127.0.0.1")
    logging.basicConfig(level=logging.WARNING if args.quiet else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    hosts = ", ".join(sorted(allowed_hosts())) or "localhost only"
    print(f"IF/GO running at http://{host}:{port}  (API: /api/..., MCP: /mcp, hosts: {hosts})", flush=True)
    uvicorn.run(create_app(), host=host, port=port, log_level="warning" if args.quiet else "info",
                access_log=not args.quiet, proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
