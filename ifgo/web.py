"""IF/GO web adapter: a JSON API for the browser UI, on top of the same engine.

Run:  python -m ifgo.web              -> http://127.0.0.1:8000
      python -m ifgo.web --port 8080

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
from pathlib import Path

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


# ------------------------------------------------------------------ plumbing
def _locked(fn, *args, **kwargs):
    # Same rule as server._wrap: one database operation at a time.
    with _lock:
        return fn(_conn, *args, **kwargs)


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
    host = request.headers.get("host", "").rsplit(":", 1)[0]
    if host not in LOCAL_HOSTS:
        return JSONResponse({"error": "Forbidden host."}, status_code=403)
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
    def _reset(conn):
        seed(conn, force=True)
        return engine.status(conn)
    return await call(_reset)


# ----------------------------------------------------------------------- app
def create_app():
    app = mcp.streamable_http_app()  # MCP at /mcp + the /api routes above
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
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    import uvicorn

    print(f"IF/GO running at http://127.0.0.1:{args.port}  (API: /api/..., MCP: /mcp)")
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
