from contextlib import closing
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import db


def build_server(session: db.ClientSession) -> MCPServer:
    server = MCPServer(
        name="brokerage-client-service",
        instructions=(
            "Account lookups for a single brokerage client. Account tools require the "
            "server to be started with --client <client_id>; they only serve that client. "
            "All monetary amounts are labeled with their currency (SGD, USD, HKD)."
        ),
    )

    @server.tool()
    def get_client_profile(client_id: str | None = None) -> dict[str, Any]:
        """Get the session client's profile: full name, account type, risk profile, residency, and account opening date.

        Requires the server to be started with --client. Only the session client is accessible.
        """
        resolved = db.resolve_client(session, client_id)
        with closing(db.connect(session.db_path)) as conn:
            return db.fetch_client(conn, resolved)

    @server.tool()
    def get_holdings(
        client_id: str | None = None,
        market: str | None = None,
        asset_class: str | None = None,
    ) -> dict[str, Any]:
        """List the session client's holdings with market value per position (quantity x current price) and totals grouped by currency.

        Every amount is labeled with its currency (SGD, USD, HKD). Optional filters:
        market (SG, US, HK) and asset_class (Equity, ETF, REIT), case-insensitive.
        Requires the server to be started with --client.
        """
        resolved = db.resolve_client(session, client_id)
        market = db.normalize_enum(market, db.MARKETS, "market")
        asset_class = db.normalize_enum(asset_class, db.ASSET_CLASSES, "asset_class")
        with closing(db.connect(session.db_path)) as conn:
            rows = db.fetch_holdings(conn, resolved, market, asset_class)
        holdings = [
            {**row, "market_value": db.market_value(row["quantity"], row["current_price"])}
            for row in rows
        ]
        by_currency: dict[str, list[float]] = {}
        for row in holdings:
            by_currency.setdefault(row["currency"], []).append(row["market_value"])
        return {
            "client_id": resolved,
            "holdings": holdings,
            "totals_by_currency": [
                {"currency": currency, "total_market_value": db.money_sum(values)}
                for currency, values in by_currency.items()
            ],
            "as_of_date": max((row["as_of_date"] for row in holdings), default=None),
        }

    @server.tool()
    def get_trades(
        client_id: str | None = None,
        status: str | None = None,
        market: str | None = None,
        side: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        ticker: str | None = None,
    ) -> dict[str, Any]:
        """List the session client's trades with a summary: total count, filled count, cancelled count, and total commission grouped by currency.

        Optional filters: status (FILLED, CANCELLED), market (SG, US, HK), side (BUY, SELL),
        ticker, and an inclusive trade_date range date_from..date_to in ISO YYYY-MM-DD.
        Enum filters are case-insensitive. Requires the server to be started with --client.
        """
        resolved = db.resolve_client(session, client_id)
        status = db.normalize_enum(status, db.TRADE_STATUSES, "status")
        market = db.normalize_enum(market, db.MARKETS, "market")
        side = db.normalize_enum(side, db.TRADE_SIDES, "side")
        date_from = db.parse_date(date_from, "date_from")
        date_to = db.parse_date(date_to, "date_to")
        if date_from is not None and date_to is not None and date_from > date_to:
            raise ToolError(f"date_from {date_from} is after date_to {date_to}.")
        with closing(db.connect(session.db_path)) as conn:
            trades = db.fetch_trades(
                conn, resolved, status, market, side, date_from, date_to, ticker
            )
        commissions: dict[str, list[float]] = {}
        for trade in trades:
            commissions.setdefault(trade["currency"], []).append(trade["commission"])
        return {
            "client_id": resolved,
            "trades": trades,
            "summary": {
                "total_count": len(trades),
                "filled_count": sum(t["status"] == "FILLED" for t in trades),
                "cancelled_count": sum(t["status"] == "CANCELLED" for t in trades),
                "total_commission_by_currency": [
                    {"currency": currency, "total_commission": db.money_sum(values)}
                    for currency, values in commissions.items()
                ],
            },
        }

    @server.tool()
    def get_cash_balances(
        client_id: str | None = None,
        currency: str | None = None,
    ) -> dict[str, Any]:
        """List the session client's cash balances, one row per currency with balance and as-of date, including zero balances.

        Optional filter: currency (SGD, USD, HKD), case-insensitive.
        Requires the server to be started with --client.
        """
        resolved = db.resolve_client(session, client_id)
        currency = db.normalize_enum(currency, db.CURRENCIES, "currency")
        with closing(db.connect(session.db_path)) as conn:
            balances = db.fetch_cash_balances(conn, resolved, currency)
        return {"client_id": resolved, "balances": balances}

    return server