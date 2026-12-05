"""Offline regression for secret handling; only synthetic credentials."""
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy.engine import URL
from disposable_pg import approved_url


def test_special_characters_roundtrip_without_manual_url_concatenation():
    password = 'synthetic @:/?#%+$ space кирилиця'
    raw = URL.create('postgresql+asyncpg', host='127.0.0.1', port=55432,
        database='expense_test', username='expense_tester', password=password).render_as_string(hide_password=False)
    assert approved_url(raw, 'yes').password == password


def test_authorized_password_repair_uses_stdin_not_command_arguments(monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / 'scripts'))
    runner = importlib.import_module('run_disposable_tests')
    fake = MagicMock(side_effect=[SimpleNamespace(stdout='expense_test|expense_tester|170012\n'), SimpleNamespace()])
    monkeypatch.setattr(runner.subprocess, 'run', fake)
    monkeypatch.setattr(runner, 'direct_probe', AsyncMock(side_effect=[False, True]))
    saved = MagicMock()
    monkeypatch.setattr(runner, 'save_secret', saved)
    generated = 'synthetic-new-password'
    monkeypatch.setattr(runner.secrets, 'token_urlsafe', lambda _: generated)
    assert runner.repair_password('synthetic-old-password') == generated
    args, kwargs = fake.call_args
    assert generated not in ' '.join(args[0])
    assert kwargs['input'] == generated + '\n' + generated + '\n'
    assert '\\password expense_tester' in args[0]
    saved.assert_called_once_with(generated)
    assert generated not in capsys.readouterr().out
