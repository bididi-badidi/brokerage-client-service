import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

MARKETS = ("SG", "US", "HK")
CURRENCIES = ("SGD", "USD", "HKD")
ASSET_CLASSES = ("Equity", "ETF", "REIT")
TRADE_STATUSES = ("FILLED", "CANCELLED")
TRADE_SIDES = ("BUY", "SELL")


@dataclass(frozen=True)
class ClientSession:
    client_id: str | None
    db_path: Path


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def resolve_client(session: ClientSession, requested: str | None) -> str:
    if requested is not None and not requested.strip():
        raise ToolError(
            "Unauthorized: client_id is blank. Omit client_id to use the session "
            "client, or pass the session client's id."
        )
    if session.client_id is None:
        raise ToolError(
            "No client session is active; account tools are unavailable. "
            "Start the server with --client <client_id>."
        )
    if requested is not None and requested != session.client_id:
        raise ToolError(
            f"Session is restricted to client {session.client_id}; "
            f"client {requested} is not accessible."
        )
    return session.client_id


def normalize_enum(value: str | None, allowed: tuple[str, ...], label: str) -> str | None:
    if value is None:
        return None
    for candidate in allowed:
        if value.strip().casefold() == candidate.casefold():
            return candidate
    raise ToolError(f"Unknown {label} '{value}'; valid values: {', '.join(allowed)}.")


def parse_date(value: str | None, label: str) -> str | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise ToolError(f"Invalid {label} '{value}'; expected ISO format YYYY-MM-DD.") from None


def money_sum(values: Iterable[float]) -> float:
    total = sum((Decimal(str(v)) for v in values), Decimal("0"))
    return float(total.quantize(Decimal("0.01")))


def market_value(quantity: int, price: float) -> float:
    return float((Decimal(quantity) * Decimal(str(price))).quantize(Decimal("0.01")))


def client_exists(conn: sqlite3.Connection, client_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM clients WHERE client_id = ?", (client_id,)
    ).fetchone()
    return row is not None


def fetch_client(conn: sqlite3.Connection, client_id: str) -> dict:
    row = conn.execute(
        "SELECT client_id, full_name, account_type, risk_profile, residency, opened_date "
        "FROM clients WHERE client_id = ?",
        (client_id,),
    ).fetchone()
    return dict(row)


def fetch_holdings(
    conn: sqlite3.Connection,
    client_id: str,
    market: str | None,
    asset_class: str | None,
) -> list[dict]:
    query = (
        "SELECT ticker, name, market, asset_class, quantity, current_price, currency, as_of_date "
        "FROM holdings WHERE client_id = ?"
    )
    params: list = [client_id]
    if market is not None:
        query += " AND market = ?"
        params.append(market)
    if asset_class is not None:
        query += " AND asset_class = ?"
        params.append(asset_class)
    query += " ORDER BY market, ticker"
    return [dict(row) for row in conn.execute(query, params)]


def fetch_trades(
    conn: sqlite3.Connection,
    client_id: str,
    status: str | None,
    market: str | None,
    side: str | None,
    date_from: str | None,
    date_to: str | None,
    ticker: str | None,
) -> list[dict]:
    query = (
        "SELECT trade_id, trade_date, ticker, market, side, quantity, price, commission, currency, status "
        "FROM trades WHERE client_id = ?"
    )
    params: list = [client_id]
    for column, value in (
        ("status", status),
        ("market", market),
        ("side", side),
        ("ticker", ticker),
    ):
        if value is not None:
            query += f" AND {column} = ?"
            params.append(value)
    if date_from is not None:
        query += " AND trade_date >= ?"
        params.append(date_from)
    if date_to is not None:
        query += " AND trade_date <= ?"
        params.append(date_to)
    query += " ORDER BY trade_date, trade_id"
    return [dict(row) for row in conn.execute(query, params)]


def fetch_cash_balances(
    conn: sqlite3.Connection, client_id: str, currency: str | None
) -> list[dict]:
    query = "SELECT currency, balance, as_of_date FROM cash_balances WHERE client_id = ?"
    params: list = [client_id]
    if currency is not None:
        query += " AND currency = ?"
        params.append(currency)
    query += " ORDER BY currency"
    return [dict(row) for row in conn.execute(query, params)]