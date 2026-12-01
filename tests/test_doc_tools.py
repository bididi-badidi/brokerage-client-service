from helpers import REPO_ROOT, call_err, call_ok

DOC_FILENAMES = {
    "account_types.md",
    "client_service_policy.md",
    "faq.md",
    "fee_schedule.md",
    "hk_equities_factsheet.md",
    "sg_equities_factsheet.md",
    "us_equities_factsheet.md",
}


def test_search_board_lot_returns_sgx_factsheet_100_share_lot():
    results = call_ok(None, "search_docs", {"query": "board lot"})["result"]
    assert results
    for entry in results:
        assert set(entry) == {"filename", "section", "content", "score"}
        assert entry["filename"] in DOC_FILENAMES
        assert entry["score"] > 0
    scores = [entry["score"] for entry in results]
    assert scores == sorted(scores, reverse=True)
    sgx = [e for e in results if e["filename"] == "sg_equities_factsheet.md"]
    assert any(
        e["section"] == "Lot Size & Tick Rules" and "100 shares" in e["content"]
        for e in sgx
    )


def test_search_stamp_duty_surfaces_hk_factsheet_and_fee_schedule_at_010_percent():
    results = call_ok(None, "search_docs", {"query": "stamp duty"})["result"]
    matches = {
        e["filename"] for e in results if "0.10%" in e["content"]
    }
    assert matches & {"hk_equities_factsheet.md", "fee_schedule.md"}


def test_read_doc_returns_full_fee_schedule_text():
    expected = (REPO_ROOT / "data" / "docs" / "fee_schedule.md").read_text(encoding="utf-8")
    result = call_ok(None, "read_doc", {"filename": "fee_schedule.md"})
    assert result == {"filename": "fee_schedule.md", "content": expected}
    assert "Flat USD 1.88 per order" in result["content"]


def test_read_doc_accepts_data_docs_prefix():
    prefixed = call_ok(None, "read_doc", {"filename": "data/docs/fee_schedule.md"})
    assert prefixed == call_ok(None, "read_doc", {"filename": "fee_schedule.md"})


def test_read_doc_unknown_filename_lists_available_documents():
    text = call_err(None, "read_doc", {"filename": "nonexistent.md"})
    assert "nonexistent.md" in text
    for filename in DOC_FILENAMES:
        assert filename in text


def test_search_without_word_tokens_is_an_error():
    text = call_err(None, "search_docs", {"query": "!!!"})
    assert "!!!" in text


def test_list_docs_returns_the_seven_documents_with_titles():
    result = call_ok(None, "list_docs")["result"]
    assert result == [
        {"filename": "account_types.md", "title": "Account Types and Rules"},
        {"filename": "client_service_policy.md", "title": "Client Service Policy and Compliance Guidelines"},
        {"filename": "faq.md", "title": "Client Service FAQ"},
        {"filename": "fee_schedule.md", "title": "Brokerage Fee Schedule"},
        {"filename": "hk_equities_factsheet.md", "title": "Hong Kong Equities Factsheet (HKEX)"},
        {"filename": "sg_equities_factsheet.md", "title": "Singapore Equities Factsheet (SGX)"},
        {"filename": "us_equities_factsheet.md", "title": "United States Equities Factsheet (NYSE / NASDAQ)"},
    ]


def test_doc_tools_work_without_a_session_client():
    assert call_ok(None, "list_docs")["result"]
    assert call_ok(None, "search_docs", {"query": "settlement"})["result"]
    assert call_ok(None, "read_doc", {"filename": "faq.md"})["content"]


def test_doc_tools_ignore_the_session_client():
    assert call_ok("C023", "list_docs") == call_ok(None, "list_docs")