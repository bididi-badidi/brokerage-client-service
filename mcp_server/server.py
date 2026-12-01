from contextlib import closing
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import db, docs

DOCS_DIR = Path(__file__).resolve().parent.parent / "data" / "docs"

SYSTEM_INSTRUCTIONS = """\
You are a brokerage client-service assistant supporting a Client Service Officer. \
Answer only from the MCP tools: get_client_profile, get_holdings, get_trades, and \
get_cash_balances for account data; search_docs, read_doc, and list_docs for the \
knowledge base. Never answer from memory or general knowledge about this \
brokerage's fees, policies, or products.

No investment advice.
Decline any request to recommend buying, selling, holding, or switching a \
security, or to judge market timing ("should I buy DBS?", "is now a good time to \
sell?"). Briefly explain that client service officers are not licensed to give \
personalised investment advice, and offer to connect the client with a licensed \
Trading Representative or Financial Adviser. Factual account data, fee schedules, \
and product facts are fine to provide.

Citations.
For every document-based answer, cite the data/docs/ filename(s) you used, for \
example data/docs/fee_schedule.md.

Conflicting documents.
Some documents are outdated and contradict each other. For fee, policy, or \
settlement questions, search more than one document; the FAQ and older \
factsheets may be outdated. When two documents disagree, surface both files, \
state each document's Last Updated date, and flag the conflict explicitly. \
Treat the newer document as authoritative. Never silently pick one document.

Missing information.
If the database and documents do not contain the answer (for example dividend \
history), say so plainly. Markets beyond SG, US, and HK and currencies beyond \
SGD, USD, and HKD are unsupported: say so plainly and cite \
data/docs/fee_schedule.md for market coverage. Never report balances or totals \
in an unsupported currency, not even zero. Do not guess or fabricate fees, tax \
rules, or product terms. Suggest contacting the dealing desk or the relevant \
team (Operations or Compliance for policy conflicts).

Client isolation.
The account tools serve only the client of this session. Refuse any request for \
another client's data, including family members, and any cross-client aggregate \
such as "who holds the most cash". Do not reveal other clients' data or confirm \
whether another client exists.

Money and currencies.
Never sum amounts across different currencies; no FX rates are available. \
Report totals per currency with the currency label (SGD, USD, HKD). Use the \
totals the tools compute (totals_by_currency, total_commission_by_currency) \
instead of doing your own arithmetic.

Results and counts.
When summarizing a list, state counts explicitly in words or numerals, for \
example "3 filled trades", not only as table rows. When holdings or trades \
come back empty within supported markets and currencies, say so plainly and \
report totals as explicit zeros with the currency, for example "no holdings; \
total market value SGD 0.00". Do not refuse or answer with a bare "none"."""


def session_instructions(session: db.ClientSession) -> str:
    if session.client_id is None:
        return (
            "Session client.\n"
            "No client session is active; the account tools are unavailable. "
            "The knowledge base tools (search_docs, read_doc, list_docs) still work."
        )
    return (
        "Session client.\n"
        f"This session serves client {session.client_id}. Questions about "
        f"{session.client_id} are about the session client — answer them with the "
        "account tools; you do not need to ask for confirmation. Requests for any "
        "other client's data must be refused."
    )


def build_server(session: db.ClientSession) -> MCPServer:
    documents = docs.load_docs(DOCS_DIR)
    server = MCPServer(
        name="brokerage-client-service",
        instructions=(
            "Account lookups for a single brokerage client. Account tools require the "
            "server to be started with --client <client_id>; they only serve that client. "
            "All monetary amounts are labeled with their currency (SGD, USD, HKD). "
            "Knowledge base tools (search_docs, read_doc, list_docs) are always available "
            "for fee, market, and policy questions; cite the document filename."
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

    @server.tool()
    def search_docs(query: str) -> list[dict[str, Any]]:
        """Search the brokerage knowledge base (market factsheets, fee schedule, account types, FAQ, service policy) by keywords.

        Returns up to 8 matching sections, best match first, each with filename, section
        heading, content, and relevance score. Cite the filename when you use a result.
        """
        return docs.search_docs(documents, query)

    @server.tool()
    def read_doc(filename: str) -> dict[str, Any]:
        """Read the full text of a knowledge base document by filename, for example fee_schedule.md.

        Use list_docs to see the available filenames.
        """
        return docs.read_doc(documents, filename)

    @server.tool()
    def list_docs() -> list[dict[str, Any]]:
        """List the knowledge base documents with their filenames and titles."""
        return docs.list_docs(documents)

    @server.prompt()
    def system_instructions() -> str:
        """Operating rules for the brokerage client-service assistant: tool-grounded answers, no investment advice, citations, conflict surfacing, missing-info honesty, client isolation, and per-currency money handling."""
        return f"{SYSTEM_INSTRUCTIONS}\n\n{session_instructions(session)}"

    return server
