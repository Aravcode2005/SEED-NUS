"""Verify the hosted IF/GO endpoint, then write the submission MCP config file.

    python scripts/make_mcp_config.py ifgo.example.com          # or a full https://.../mcp URL
    python scripts/make_mcp_config.py ifgo.example.com --out mcp-config.json

The file is written only after the endpoint passes, over real MCP Streamable HTTP:
  1. initialize + list tools: every tool the judges' flow needs is present
  2. get_status answers with a result (not an error) in under 5 seconds
  3. reconcile answers balanced
Output format is exactly the one in the submission checklist:
  {"mcpServers": {"ifgo": {"type": "http", "url": "https://<domain>/mcp"}}}
Exit code 0 only when the file was written.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

REPO = Path(__file__).resolve().parent.parent
REQUIRED_TOOLS = {
    "reset_demo_data", "create_trip", "set_preferences", "search_flights", "search_stays", "search_activities",
    "compare_options", "book_item", "change_booking", "cancel_booking", "update_trip", "approve_action",
    "get_trip_summary", "get_status", "reconcile",
}


def endpoint(target: str, allow_http: bool) -> str:
    """'ifgo.example.com' or 'https://ifgo.example.com[/mcp]' -> 'https://ifgo.example.com/mcp'."""
    if "://" not in target:
        target = "https://" + target
    u = urlparse(target)
    if u.scheme != "https" and not allow_http:
        sys.exit(f"The submission needs a public HTTPS endpoint; got {target!r} (use --allow-http only for local tests).")
    if not u.netloc:
        sys.exit(f"Not a host or URL: {target!r}")
    return f"{u.scheme}://{u.netloc}/mcp"


def payload(res) -> object:
    data = getattr(res, "structured_content", None)
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    if data is None:
        texts = [getattr(c, "text", "") for c in (getattr(res, "content", None) or [])]
        try:
            data = json.loads("".join(texts)) if texts else None
        except ValueError:
            data = "".join(texts)
    return data


async def check(url: str) -> list[str]:
    problems: list[str] = []
    http = httpx2.AsyncClient(timeout=httpx2.Timeout(15.0, read=30.0))
    async with http:
        async with Client(streamable_http_client(url, http_client=http), read_timeout_seconds=30) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            print(f"  tools listed: {len(tools)}")
            missing = REQUIRED_TOOLS - tools
            if missing:
                problems.append(f"missing tools: {', '.join(sorted(missing))}")
            for name, want in (("get_status", "budget"), ("reconcile", "balanced")):
                t0 = time.perf_counter()
                res = await asyncio.wait_for(client.call_tool(name, {}), 5)
                ms = (time.perf_counter() - t0) * 1000
                data = payload(res)
                ok = isinstance(data, dict) and "error" not in data and want in data and not getattr(res, "is_error", False)
                if name == "reconcile" and ok and data.get("balanced") is not True:
                    ok = False
                print(f"  {name}: {'OK' if ok else 'FAIL'} in {ms:.0f} ms")
                if not ok:
                    problems.append(f"{name} returned {str(data)[:200]}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="hosted domain, e.g. ifgo.example.com, or the full https URL")
    ap.add_argument("--out", default=str(REPO / "mcp-config.json"), help="where to write (default: repo root)")
    ap.add_argument("--allow-http", action="store_true", help="accept http:// (local testing only)")
    args = ap.parse_args()

    url = endpoint(args.target, args.allow_http)
    print(f"Checking {url}")
    try:
        problems = asyncio.run(check(url))
    except Exception as e:  # unreachable host, TLS error, 421/403 host check, timeout...
        while getattr(e, "exceptions", None):  # exception groups: show the real cause, not "TaskGroup"
            e = e.exceptions[0]
        problems = [f"could not talk MCP to {url}: {type(e).__name__}: {e}"]
    if problems:
        print("NOT WRITTEN. Fix these first:\n  - " + "\n  - ".join(problems))
        print("Hints: deploy is always-on? IFGO_ALLOWED_HOSTS includes this domain (or *)? URL ends in /mcp?")
        return 1
    config = {"mcpServers": {"ifgo": {"type": "http", "url": url}}}
    Path(args.out).write_text(json.dumps(config, indent=2) + "\n")
    print(f"Wrote {args.out}:\n{json.dumps(config, indent=2)}")
    print(f"Connect Claude Code with:  claude mcp add --transport http ifgo {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
