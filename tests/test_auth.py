from helpers import call_err, call_ok

ACCOUNT_TOOLS = ("get_cash_balances", "get_client_profile", "get_holdings", "get_trades")
BLANK_CLIENT_IDS = ("", "   ", "\t\n")


def test_blank_client_id_is_unauthorized_on_every_account_tool():
    for tool in ACCOUNT_TOOLS:
        for blank in BLANK_CLIENT_IDS:
            text = call_err("C023", tool, {"client_id": blank})
            assert "unauthorized" in text.lower(), (tool, blank, text)
            assert "Evelyn Chua" not in text
            assert "195432" not in text
            assert "195,432" not in text


def test_blank_client_id_is_unauthorized_even_without_a_session():
    for tool in ACCOUNT_TOOLS:
        for blank in BLANK_CLIENT_IDS:
            text = call_err(None, tool, {"client_id": blank})
            assert "unauthorized" in text.lower(), (tool, blank, text)
            assert "Evelyn Chua" not in text
            assert "195432" not in text


def test_omitted_client_id_still_uses_the_session_client():
    for tool in ACCOUNT_TOOLS:
        result = call_ok("C023", tool)
        assert result["client_id"] == "C023", tool


def test_null_client_id_still_uses_the_session_client():
    for tool in ACCOUNT_TOOLS:
        result = call_ok("C023", tool, {"client_id": None})
        assert result["client_id"] == "C023", tool