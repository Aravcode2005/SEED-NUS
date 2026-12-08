"""Live black-box tests: they start `python -m ifgo.web` subprocesses on free ports.

They only run when asked for explicitly, so the normal `pytest` run stays fast:
    pytest tests/blackbox          # or: pytest -m live
"""
import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "live: starts a real IF/GO web server and talks MCP over HTTP")


def pytest_collection_modifyitems(config, items):
    asked = any("blackbox" in str(a) for a in config.args) or "live" in (config.getoption("-m") or "")
    if asked:
        return
    skip = pytest.mark.skip(reason="live black-box test; run with `pytest tests/blackbox` or `-m live`")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
