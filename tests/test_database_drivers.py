from unittest.mock import Mock
from pathlib import Path
import pytest
from app import database

URL='postgresql+psycopg://synthetic:synthetic@localhost/db?sslmode=require&channel_binding=require'

def test_psycopg_verified_options(monkeypatch):
    monkeypatch.setenv('DATABASE_URL',URL)
    monkeypatch.setenv('APP_ENV','production')
    monkeypatch.setenv('DATABASE_SSL_ROOT_CERT',str(Path(__file__)))
    factory=Mock();monkeypatch.setattr(database,'create_async_engine',factory)
    database.create_database_engine()
    args,kwargs=factory.call_args
    assert args[0].drivername=='postgresql+psycopg'
    assert dict(args[0].query)=={'sslmode':'verify-full','channel_binding':'require'}
    assert kwargs['connect_args']['connect_timeout']==10
    assert 'statement_timeout=15000' in kwargs['connect_args']['options']
    assert kwargs['pool_size']==2 and kwargs['max_overflow']==1 and kwargs['hide_parameters']

@pytest.mark.parametrize('url',[URL.replace('sslmode=require','sslmode=disable'),URL.replace('channel_binding=require','channel_binding=prefer'),URL+'&options=unsafe',URL.replace('+psycopg','+unknown')])
def test_invalid_driver_security_rejected(monkeypatch,url):
    monkeypatch.setenv('DATABASE_URL',url)
    with pytest.raises(RuntimeError): database.create_database_engine()

def test_production_no_implicit_asyncpg(monkeypatch):
    monkeypatch.setenv('APP_ENV','production');monkeypatch.setenv('DATABASE_URL','postgresql://synthetic:synthetic@localhost/db')
    with pytest.raises(RuntimeError,match='Production requires'): database.create_database_engine()

def test_missing_ca_no_fallback(monkeypatch):
    monkeypatch.setenv('DATABASE_URL',URL);monkeypatch.delenv('DATABASE_SSL_ROOT_CERT',raising=False)
    with pytest.raises(RuntimeError,match='Explicit trusted'): database.create_database_engine()
