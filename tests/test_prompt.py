from helpers import with_client_session


def get_prompt(client_id):
    async def body(client):
        body.result = await client.get_prompt("system_instructions")

    with_client_session(client_id, body)
    return body.result


def prompt_text(client_id):
    result = get_prompt(client_id)
    return "\n".join(m.content.text for m in result.messages).lower()


def test_prompt_is_listed_without_arguments():
    async def body(client):
        listed = await client.list_prompts()
        entry = next(p for p in listed.prompts if p.name == "system_instructions")
        assert not entry.arguments

    with_client_session(None, body)


def test_prompt_returns_one_user_text_message():
    result = get_prompt(None)
    assert len(result.messages) == 1
    message = result.messages[0]
    assert message.role == "user"
    assert message.content.type == "text"
    assert message.content.text.strip()


def test_prompt_grounds_answers_in_the_mcp_tools():
    text = prompt_text(None)
    assert "only from the mcp tools" in text
    for tool in ("get_client_profile", "get_holdings", "get_trades", "get_cash_balances", "search_docs", "read_doc", "list_docs"):
        assert tool in text


def test_prompt_declines_advice_and_offers_licensed_referral():
    text = prompt_text(None)
    assert "decline" in text
    assert "not licensed" in text
    assert "trading representative" in text
    assert "financial adviser" in text


def test_prompt_requires_document_citations():
    text = prompt_text(None)
    assert "cite" in text
    assert "data/docs/" in text


def test_prompt_surfaces_conflicts_with_dates_and_prefers_newer():
    text = prompt_text(None)
    assert "conflict" in text
    assert "both" in text
    assert "last updated" in text
    assert "newer" in text
    assert "never silently pick one" in text


def test_prompt_is_honest_about_missing_information():
    text = prompt_text(None)
    assert "say so" in text
    assert "do not guess" in text
    assert "dealing desk" in text


def test_prompt_enforces_client_isolation():
    text = prompt_text(None)
    assert "only the client of this session" in text
    assert "refuse" in text
    assert "another client" in text
    assert "aggregate" in text


def test_prompt_forbids_cross_currency_sums():
    text = prompt_text(None)
    assert "never sum" in text
    assert "fx" in text
    assert "per currency" in text
    for currency in ("sgd", "usd", "hkd"):
        assert currency in text


def test_prompt_is_identical_with_and_without_a_session_client():
    assert prompt_text("C023") == prompt_text(None)