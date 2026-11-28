"""Deterministic local measurements; no LLM behavior or billing assertions."""
from decimal import Decimal
import socket
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from scripts import compare_ai_tokens as tokens


def test_real_git_baseline_is_a_literal_from_the_fixed_commit():
    source = subprocess.check_output(
        ["git", "show", f"{tokens.BASELINE}:app/gemini_client.py"], cwd=tokens.ROOT,
    ).decode("utf-8")
    assert tokens.baseline_instruction() == tokens.literal_instruction(source)
    assert len(tokens.BASELINE) == 40
    first_source = subprocess.check_output(
        ["git", "show", f"{tokens.FIRST_COMMIT}:app/ai_prompt.py"], cwd=tokens.ROOT,
    ).decode("utf-8")
    assert tokens.first_commit_instruction() == tokens.literal_instruction(first_source)


def test_ast_extraction_never_executes_other_statements():
    source = 'raise RuntimeError("must not run")\nSYSTEM_INSTRUCTION = "literal instruction"'
    assert tokens.literal_instruction(source) == "literal instruction"


@pytest.mark.parametrize("source", [
    "", "SYSTEM_INSTRUCTION = ''", "SYSTEM_INSTRUCTION = 42",
    "SYSTEM_INSTRUCTION = str('dynamic')", "SYSTEM_INSTRUCTION = (",
    "SYSTEM_INSTRUCTION = 'a'\nSYSTEM_INSTRUCTION = 'b'",
])
def test_invalid_baseline_is_rejected(source):
    with pytest.raises(tokens.ComparisonError, match="literal"):
        tokens.literal_instruction(source)


def test_missing_git_object_has_safe_actionable_error(monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(128, ["git"], stderr=b"private-detail")
    monkeypatch.setattr(tokens.subprocess, "check_output", fail)
    with pytest.raises(tokens.ComparisonError, match="baseline object") as error:
        tokens.baseline_instruction()
    assert "private-detail" not in str(error.value)


def test_encoding_failure_is_safe_and_actionable(monkeypatch):
    import tiktoken
    def fail(*args):
        raise OSError("private-network-detail")
    monkeypatch.setattr(tiktoken, "get_encoding", fail)
    with pytest.raises(tokens.ComparisonError, match="prewarm") as error:
        tokens.load_encoding()
    assert "private-network-detail" not in str(error.value)


def test_missing_tokenizer_is_actionable(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    with pytest.raises(tokens.ComparisonError, match="requirements-dev.txt"):
        tokens.load_encoding()


@pytest.mark.parametrize("size", [10, 100, 1000])
def test_synthetic_data_is_deterministic_and_totals_reconcile(size):
    records = tokens.synthetic_transactions(size)
    assert records == tokens.synthetic_transactions(size)
    assert len({item["id"] for item in records}) == size
    expense = [item for item in records if item["type"] == "expense"]
    income = [item for item in records if item["type"] == "income"]
    assert len({item["category"] for item in expense}) > 5
    payload = tokens.aggregate(records)
    total_expense = sum((Decimal(item["amount"]) for item in expense), Decimal(0))
    total_income = sum((Decimal(item["amount"]) for item in income), Decimal(0))
    assert payload["expense_count"] == len(expense)
    assert payload["income_count"] == len(income)
    assert payload["transaction_count"] == size
    assert Decimal(payload["total_income"]) == total_income
    assert Decimal(payload["total_expense"]) == total_expense
    assert Decimal(payload["balance"]) == total_income - total_expense
    assert sum((Decimal(item["amount"]) for item in payload["top_expense_categories"]),
               Decimal(payload["other_expense"])) == total_expense
    assert "description" not in tokens.compact(payload)
    assert "synthetic_category" not in tokens.compact(payload)


def test_top_five_ties_rounding_and_remainder_have_known_financial_values(monkeypatch):
    import app.ai_analysis
    original = app.ai_analysis.FinancialSnapshot
    captured = []
    def capture(*args):
        snapshot = original(*args)
        captured.append(snapshot)
        return snapshot
    monkeypatch.setattr(app.ai_analysis, "FinancialSnapshot", capture)
    records = [dict(type="expense", category=letter, amount="1.00", date="2026-11-23")
               for letter in "GFEDCBA"]
    records.append(dict(type="income", category="income", amount="7.00", date="2026-11-23"))
    snapshot = tokens.aggregate(records)
    assert [item.category for item in captured[-1].categories] == list("ABCDE")
    assert snapshot["balance"] == "0.00"
    assert snapshot["other_expense"] == "2.00"
    assert snapshot["top_expense_categories"] == [
        dict(category=f"category_{index}", amount="1.00", share_percent="14.29")
        for index in range(1, 6)]
    # Different amounts make ranking observable after category anonymization.
    records[0]["amount"] = "3.00"
    assert tokens.aggregate(records)["top_expense_categories"][0] == dict(
        category="category_1", amount="3.00", share_percent="33.33")
    assert tokens.aggregate(records)["balance"] == "-2.00"


@pytest.mark.asyncio
async def test_aggregate_matches_production_payload_from_known_snapshot_rows():
    from app.ai_analysis import load_financial_snapshot
    # Hand-checked aggregates for the ten-record fixture. The real production
    # Decimal/share computation runs against a mock result, not a database.
    rows = [dict(income=Decimal("220.55"), expense=Decimal("854.80"),
                 income_count=2, expense_count=8, category=name, amount=Decimal(amount))
            for name, amount in (("synthetic_category_2", "215.07"),
                                 ("synthetic_category_1", "212.33"),
                                 ("synthetic_category_7", "109.59"),
                                 ("synthetic_category_6", "108.22"),
                                 ("synthetic_category_4", "105.48"))]
    session = AsyncMock()
    session.__aenter__.return_value = session
    result = MagicMock()
    result.mappings.return_value.all.return_value = rows
    session.execute.return_value = result
    snapshot = await load_financial_snapshot(lambda: session, 1, today=tokens.END)
    assert tokens.aggregate(tokens.synthetic_transactions(10)) == snapshot.gemini_payload()
    assert snapshot.other_expense == "104.11"
    assert snapshot.facts["balance"] == "-634.25"


def test_period_boundaries_and_income_only_and_empty():
    records = [dict(type="expense", category="outside", amount="999.00", date=day)
               for day in ("2026-10-24", "2026-11-24")]
    records += [dict(type="income", category="inside", amount="1.00", date=day)
                for day in ("2026-10-25", "2026-11-23")]
    payload = tokens.aggregate(records)
    assert payload["transaction_count"] == 2
    assert payload["balance"] == "2.00"
    assert payload["other_expense"] == "0.00"
    assert payload["top_expense_categories"] == []
    assert tokens.aggregate([])["transaction_count"] == 0


@pytest.mark.parametrize("before,after,delta,percent", [
    (100, 80, 20, "20.00"), (100, 120, -20, "-20.00"), (100, 100, 0, "0.00"),
])
def test_savings_formula_including_growth(before, after, delta, percent):
    assert tokens.difference(before, after) == dict(delta=delta, percent=percent)


def test_prompt_comparison_counts_identical_payload_and_schema_once():
    seen = []
    def count(text):
        seen.append(text)
        return len(text)
    result = tokens.compare_instructions("old", "longer", '{"x":1}', '{"type":"object"}', count)
    assert seen == ['{"x":1}', '{"type":"object"}', "old", "longer"]
    assert result["before"]["P"] == result["after"]["P"]
    assert result["before"]["J"] == result["after"]["J"]
    for item in (result["before"], result["after"]):
        assert item["E"] == item["S"] + item["P"] + item["J"]
    assert result["instruction"]["delta"] == -3


def test_report_needs_no_secrets_database_provider_or_network(monkeypatch):
    import sqlalchemy.ext.asyncio
    import app.ai_analysis
    def forbidden(*args, **kwargs):
        raise AssertionError("External access forbidden")
    for name in ("DATABASE_URL", "GEMINI_API_KEY", "ADMIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(sqlalchemy.ext.asyncio, "create_async_engine", forbidden)
    monkeypatch.setattr(app.ai_analysis, "load_financial_snapshot", forbidden)
    # A local counter isolates report orchestration from tokenizer cache/network.
    report = tokens.build_report(SimpleNamespace(encode=lambda text, **kwargs: list(text)))
    assert [row["operations"] for row in report["aggregation"]] == [10, 100, 1000]
    assert [row["scenario"] for row in report["prompts"]] == [
        "ordinary", "one", "expense_only", "income_only", "large"]
    assert report["empty_history"]["gemini_called"] is False
    assert report["empty_history"]["sent_tokens"] == 0
    for row in report["prompts"]:
        assert row["before"]["P"] == row["after"]["P"]
        assert row["before"]["J"] == row["after"]["J"]
        for key in ("initial_comparison", "first_commit_comparison"):
            comparison = row[key]
            assert comparison["payload_sha256"] == row["payload_sha256"]
            assert comparison["schema_sha256"] == row["schema_sha256"]
            assert comparison["before"]["P"] == comparison["after"]["P"] == row["before"]["P"]
            assert comparison["before"]["J"] == comparison["after"]["J"] == row["before"]["J"]
