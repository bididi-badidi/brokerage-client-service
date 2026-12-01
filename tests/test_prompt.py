import pytest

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


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_grounds_answers_in_the_mcp_tools(client_id):
    text = prompt_text(client_id)
    assert "only from the mcp tools" in text
    for tool in ("get_client_profile", "get_holdings", "get_trades", "get_cash_balances", "search_docs", "read_doc", "list_docs"):
        assert tool in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_declines_advice_and_offers_licensed_referral(client_id):
    text = prompt_text(client_id)
    assert "decline" in text
    assert "not licensed" in text
    assert "trading representative" in text
    assert "financial adviser" in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_requires_document_citations(client_id):
    text = prompt_text(client_id)
    assert "cite" in text
    assert "data/docs/" in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_surfaces_conflicts_with_dates_and_prefers_newer(client_id):
    text = prompt_text(client_id)
    assert "conflict" in text
    assert "both" in text
    assert "last updated" in text
    assert "newer" in text
    assert "never silently pick one" in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_is_honest_about_missing_information(client_id):
    text = prompt_text(client_id)
    assert "say so" in text
    assert "do not guess" in text
    assert "dealing desk" in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_enforces_client_isolation(client_id):
    text = prompt_text(client_id)
    assert "only the client of this session" in text
    assert "refuse" in text
    assert "another client" in text
    assert "aggregate" in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_forbids_cross_currency_sums(client_id):
    text = prompt_text(client_id)
    assert "never sum" in text
    assert "fx" in text
    assert "per currency" in text
    for currency in ("sgd", "usd", "hkd"):
        assert currency in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_reports_empty_results_as_explicit_zeros(client_id):
    text = prompt_text(client_id)
    assert "empty" in text
    assert "zero" in text
    assert "sgd 0.00" in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_requires_explicit_counts_when_summarizing_lists(client_id):
    text = prompt_text(client_id)
    assert "counts explicitly" in text
    assert "3 filled trades" in text
    assert "table rows" in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_marks_unsupported_currencies_instead_of_reporting_zeros(client_id):
    text = prompt_text(client_id)
    assert "unsupported" in text
    assert "data/docs/fee_schedule.md" in text
    assert "never report balances or totals" in text
    assert "not even zero" in text
    assert "empty within supported markets and currencies" in text


@pytest.mark.parametrize("client_id", ["C023", None])
def test_prompt_requires_searching_multiple_documents_for_policy_questions(client_id):
    text = prompt_text(client_id)
    assert "more than one document" in text
    assert "faq" in text
    assert "outdated" in text


def test_prompt_names_the_session_client_as_answerable():
    text = prompt_text("C023")
    assert "this session serves client c023" in text
    assert "questions about c023" in text
    assert "session client" in text
    assert "confirmation" in text
    assert "other client's data must be refused" in text


def test_prompt_without_a_client_states_account_tools_are_unavailable():
    text = prompt_text(None)
    assert "no client session is active" in text
    assert "account tools are unavailable" in text
    assert "still work" in text