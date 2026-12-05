"""Negative guards run offline, before any engine or network is constructed."""
from unittest.mock import AsyncMock, MagicMock
import pytest
from sqlalchemy.engine import URL
from disposable_pg import approved_url, verify_identity


def lab_url(**changes):
    values = dict(drivername="postgresql+asyncpg", host="127.0.0.1", port=55432,
                  database="expense_test", username="expense_tester", password="synthetic-only")
    values.update(changes)
    return URL.create(**values).render_as_string(hide_password=False)


@pytest.mark.parametrize("change", [dict(host="localhost"), dict(host="neon.invalid"),
    dict(port=55433), dict(database="postgres"), dict(username="postgres"),
    dict(query={"search_path": "public"}), dict(drivername="postgresql"), dict(password="")])
def test_rejects_unapproved_endpoint(change):
    with pytest.raises(ValueError):
        approved_url(lab_url(**change), "yes")


@pytest.mark.parametrize("opt_in", [None, "", "true", "no"])
def test_requires_disposable_opt_in(opt_in):
    with pytest.raises(ValueError):
        approved_url(lab_url(), opt_in)


def test_approved_exact_endpoint():
    assert approved_url(lab_url(), "yes").database == "expense_test"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [dict(database="postgres"), dict(username="other"),
    dict(port=55432), dict(version=160000), dict(version=180000)])
async def test_rejects_actual_sql_identity(change):
    row = dict(database="expense_test", username="expense_tester", port=5432, version=170012)
    result = MagicMock()
    result.mappings.return_value.one.return_value = {**row, **change}
    connection = AsyncMock()
    connection.execute.return_value = result
    with pytest.raises(ValueError):
        await verify_identity(connection)
