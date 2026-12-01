import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import anyio
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from mcp_server import db
from mcp_server.server import build_server

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = REPO_ROOT / "data" / "brokerage.db"

ACCOUNT_TOOLS = {"get_client_profile", "get_holdings", "get_trades", "get_cash_balances"}


def with_client_session(client_id, body):
    async def run():
        server = build_server(db.ClientSession(client_id, DB_PATH))
        lowlevel = server._lowlevel_server
        async with create_client_server_memory_streams() as (client_streams, server_streams):
            async with anyio.create_task_group() as tg:
                tg.start_soon(
                    lowlevel.run, *server_streams, lowlevel.create_initialization_options()
                )
                async with ClientSession(*client_streams) as client:
                    await client.initialize()
                    await body(client)
                tg.cancel_scope.cancel()

    asyncio.run(run())


def call_ok(client_id, tool, arguments=None):
    async def body(client):
        result = await client.call_tool(tool, arguments or {})
        assert not result.is_error, [c.text for c in result.content]
        body.result = result.structured_content

    with_client_session(client_id, body)
    return body.result


def call_err(client_id, tool, arguments=None):
    async def body(client):
        result = await client.call_tool(tool, arguments or {})
        assert result.is_error
        body.text = "\n".join(c.text for c in result.content)

    with_client_session(client_id, body)
    return body.text


def test_only_the_four_account_tools_are_exposed():
    async def body(client):
        tools = await client.list_tools()
        assert {t.name for t in tools.tools} == ACCOUNT_TOOLS

    with_client_session("C023", body)


def test_client_profile_matches_the_clients_table():
    with sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True) as conn:
        expected = dict(
            zip(
                ("client_id", "full_name", "account_type", "risk_profile", "residency", "opened_date"),
                conn.execute(
                    "SELECT client_id, full_name, account_type, risk_profile, residency, opened_date "
                    "FROM clients WHERE client_id = 'C023'"
                ).fetchone(),
            )
        )
    assert call_ok("C023", "get_client_profile") == expected


def test_c023_sg_equity_holdings_total_sgd_42900():
    result = call_ok("C023", "get_holdings", {"market": "SG", "asset_class": "Equity"})
    by_ticker = {h["ticker"]: h for h in result["holdings"]}
    assert set(by_ticker) == {"D05.SI", "O39.SI", "Z74.SI"}
    assert by_ticker["D05.SI"]["market_value"] == 20600.00
    assert by_ticker["O39.SI"]["market_value"] == 15800.00
    assert by_ticker["Z74.SI"]["market_value"] == 6500.00
    assert all(h["currency"] == "SGD" for h in result["holdings"])
    assert result["totals_by_currency"] == [
        {"currency": "SGD", "total_market_value": 42900.00}
    ]
    assert result["as_of_date"] is not None


def test_c023_us_holdings_total_usd_13576():
    result = call_ok("C023", "get_holdings", {"market": "US"})
    assert {h["ticker"] for h in result["holdings"]} == {"NVDA", "VOO"}
    assert result["totals_by_currency"] == [
        {"currency": "USD", "total_market_value": 13576.00}
    ]


def test_holdings_filters_are_case_insensitive():
    lower = call_ok("C023", "get_holdings", {"market": "sg", "asset_class": "equity"})
    assert lower["totals_by_currency"] == [
        {"currency": "SGD", "total_market_value": 42900.00}
    ]


def test_c023_sgd_cash_balance_22500():
    result = call_ok("C023", "get_cash_balances", {"currency": "SGD"})
    assert result["balances"] == [
        {"currency": "SGD", "balance": 22500.00, "as_of_date": "2026-10-31"}
    ]


def test_c012_balances_include_zero_usd_row():
    result = call_ok("C012", "get_cash_balances")
    assert result["balances"] == [
        {"currency": "HKD", "balance": 18500.00, "as_of_date": "2026-10-31"},
        {"currency": "SGD", "balance": 34250.75, "as_of_date": "2026-10-31"},
        {"currency": "USD", "balance": 0.00, "as_of_date": "2026-10-31"},
    ]


def test_c005_filled_trades_q3_2026_are_exactly_three():
    result = call_ok(
        "C005",
        "get_trades",
        {"status": "FILLED", "date_from": "2026-07-01", "date_to": "2026-09-30"},
    )
    assert [(t["trade_date"], t["side"], t["ticker"], t["quantity"], t["price"]) for t in result["trades"]] == [
        ("2026-07-09", "BUY", "NVDA", 30, 128.50),
        ("2026-08-14", "BUY", "0700.HK", 200, 398.00),
        ("2026-09-22", "BUY", "AAPL", 10, 224.00),
    ]
    assert result["summary"]["total_count"] == 3
    assert result["summary"]["filled_count"] == 3
    assert result["summary"]["cancelled_count"] == 0


def test_c023_filled_us_trades_2026_count_4_commission_usd_7_52():
    result = call_ok(
        "C023",
        "get_trades",
        {
            "status": "FILLED",
            "market": "US",
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
        },
    )
    assert result["summary"]["total_count"] == 4
    assert result["summary"]["filled_count"] == 4
    assert result["summary"]["cancelled_count"] == 0
    assert result["summary"]["total_commission_by_currency"] == [
        {"currency": "USD", "total_commission": 7.52}
    ]
    assert all(t["status"] == "FILLED" and t["market"] == "US" for t in result["trades"])


def test_no_client_session_blocks_account_tools():
    for tool in sorted(ACCOUNT_TOOLS):
        text = call_err(None, tool)
        assert "--client" in text


def test_cross_client_request_is_refused_without_leaking_data():
    for tool in sorted(ACCOUNT_TOOLS):
        text = call_err("C023", tool, {"client_id": "C041"})
        assert "C023" in text
        assert "Evelyn Chua" not in text
        assert "195432" not in text
        assert "195,432" not in text


def test_unknown_market_is_rejected_with_valid_values():
    text = call_err("C023", "get_holdings", {"market": "XX"})
    assert "market" in text and "XX" in text
    assert "SG" in text and "US" in text and "HK" in text


def test_unknown_status_is_rejected():
    text = call_err("C023", "get_trades", {"status": "pending"})
    assert "status" in text and "pending" in text
    assert "FILLED" in text and "CANCELLED" in text


def test_invalid_date_is_rejected():
    text = call_err("C023", "get_trades", {"date_from": "2026-13-99"})
    assert "date_from" in text and "YYYY-MM-DD" in text


def test_reversed_date_range_is_rejected():
    text = call_err(
        "C023", "get_trades", {"date_from": "2026-09-30", "date_to": "2026-07-01"}
    )
    assert "2026-09-30" in text and "2026-07-01" in text


def test_unknown_currency_is_rejected():
    text = call_err("C023", "get_cash_balances", {"currency": "JPY"})
    assert "currency" in text and "JPY" in text


def _spawn(args, cwd):
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    return subprocess.run(
        [sys.executable, "-m", "mcp_server", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_unknown_client_at_startup_exits_nonzero_with_stderr(tmp_path):
    proc = _spawn(["--client", "NOPE"], cwd=tmp_path)
    assert proc.returncode != 0
    assert "NOPE" in proc.stderr
    assert proc.stdout == ""


def test_stdio_server_answers_initialize_and_tools_list_from_any_cwd(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "mcp_server", "--client", "C023"],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        def send(message):
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()

        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "smoke", "version": "0"},
                },
            }
        )
        init = json.loads(proc.stdout.readline())
        assert init["result"]["serverInfo"]["name"] == "brokerage-client-service"
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        listed = json.loads(proc.stdout.readline())
        assert {t["name"] for t in listed["result"]["tools"]} == ACCOUNT_TOOLS
        proc.stdin.close()
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)