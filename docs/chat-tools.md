# Read-only financial chat tools (lesson 11, block 1)

This block adds no HTTP route, LLM client, graph, memory store or frontend.
`app/chat_tools.py` uses the existing `Transaction` model and session factory.
The existing 30-day AI analysis remains independent.

## Trusted context versus model arguments

The future authenticated server constructs `ToolContext(session_factory,
owner_id, alias_key, thread_id)`. The owner is the internal `users.id` selected
by server configuration, not a Telegram ID or a model argument. Current local
authorization still uses `require_admin`; tools do not authenticate themselves.
Never deserialize model input into ToolContext or expose its fields as a tool
schema. Future dispatch must validate the complete arguments with
`PeriodArguments` / `TopExpensesArguments`, rejecting additional fields, and
allow only the three functions below.

```python
context = ToolContext(session_factory, owner_id=allowed_user_id)
period = {"start_date": "2026-06-01", "end_date": "2026-06-30"}
summary = await get_transactions_summary(period, context=context)
categories = await get_category_totals(period, context=context)
top = await get_top_expenses(period, 3, context=context)
```

Period fields are strict ISO calendar-date strings, both inclusive. A period
contains 1–366 calendar days. The tools filter `Transaction.date`, never
`created_at`. Dates already represent the application's Europe/Kyiv calendar;
there is no UTC conversion of SQL DATE values. Relative dates and a missing
year must be resolved by the future chat before invoking a tool.

## Result contracts

All results include `period` and `currency: "UAH"`. Money is Decimal-based and
serialized as strings with two fractional digits; floats from a malformed DB
adapter are rejected. Large balance subtraction uses an expanded Decimal
context, following the existing financial snapshot implementation.

* `get_transactions_summary`: `total_income`, `total_expense`, signed `balance`,
  and `transaction_count`. Count includes income and expense records.
* `get_category_totals`: `categories` (at most 20 entries with `category` alias
  and `amount`), `total_expense`, `other_expense`, `other_category_count`,
  `truncated`. Expenses only; order is aggregate amount descending, internal
  category ID ascending for ties. Remainder is aggregated in SQL, not dropped.
* `get_top_expenses`: `expenses` with `date`, `amount`, `category` alias.
  Strict integer `limit` is required, 1–10. Order is amount descending, then
  calendar date descending, then internal transaction ID descending for ties.

Empty periods return zeros and empty lists. Category totals and their remainder
come from one SQL statement, preserving one statement snapshot. Calls to
different tools need not see the same snapshot if transactions change between
calls. No DB session is held after the tool returns.

## Privacy and bounds

No raw category names, descriptions, user IDs, transaction IDs or database
category IDs are returned. Category aliases are HMAC-SHA256-derived opaque
values (128-bit truncated digest), bound to owner and a random 32-byte key.
The future dialogue must retain the same key in trusted metadata and discard it
with that dialogue. New contexts generate a new key by default. Never send the
key to an LLM or log it. This is a pseudonym, not encryption; digest collision
probability is negligible, not mathematically zero.

There is no alias cache or accumulating category registry. Alias generation
depends on internal IDs, not ranking, so aliases remain stable across periods
and tools. This block does not provide a real-name alias lookup. Tools cannot
prevent a user from entering private information into a future chat message.

Only parameterized SQLAlchemy financial SELECTs are constructed. PostgreSQL
uses a fixed `SET TRANSACTION READ ONLY` control command before reads and a
parameterized `SELECT set_config('statement_timeout', '10000', true)`. The latter
setting is transaction-local, never global. Both controls and the financial
query share one transaction/session. If either control fails, no financial
SELECT is attempted. No CRUD functions, arbitrary SQL, DDL, commits of financial
changes, provider calls or environment loading are exposed by these tools.

An application deadline of 10 seconds covers session acquisition, transaction
setup, reads and normal cleanup. It relies on cooperative async cancellation;
blocking adapters or cancellation-resistant drivers can exceed it. PostgreSQL
statement timeout adds a separate server-side bound after setup. There is no
automatic retry. PostgreSQL SQLSTATE 57014 is reported as timeout; that code can
also represent query cancellation. Other DB failures become unavailable.

`ToolFailure.code` is one of `invalid_parameters`, `timeout`, `unavailable`.
Task cancellation propagates as `CancelledError`. Structured `chat_tool_completed`
logs contain tool name, validated dates/limit, optional UUID thread ID, status,
duration and result count. Invalid input values, money, aliases, raw exception
messages and tracebacks are not logged. Logging handlers must also avoid adding
credentials or request bodies independently of these tools.

## Verification

`tests/test_chat_tools.py` executes real SELECTs against disposable in-memory
SQLite, with an async adapter around synchronous SQLite for small fixtures.
It tests owner isolation, date boundaries, Decimal-facing contracts, truncation,
stable aliases, validation, safe logs, failures, deadlines and cancellation.

PostgreSQL transaction ordering, bind parameters and timeout error mapping are
tested with mocks and PostgreSQL SQL compilation only. They do not prove a real
server rejects writes or restores pool settings. SQLite NUMERIC aggregation is
not equivalent to PostgreSQL exact NUMERIC arithmetic at arbitrary scales;
large Decimal subtraction is also tested with synthetic Decimal DB results.
No Neon or external API is required.

## Local PostgreSQL integration

`tests/test_chat_tools_postgres.py` uses real asyncpg, AsyncSession and the
existing Tool functions. It accepts only an explicit
`LESSON11_TEST_DATABASE_URL` for host `127.0.0.1`, host port `55433`, database
`lesson11_tools_test`, user `lesson11_test`, driver `postgresql+asyncpg`, with
no URL options. Missing configuration skips the nine database tests; invalid
configuration fails before connection. There is no DATABASE_URL fallback or
dotenv loading. Do not enable pytest `--showlocals` when handling credentials.

Before any schema/table creation, each fixture verifies current database,
current user, internal server port `5432`, and PostgreSQL major version 17.
Each test creates its own `lesson11_tools_<uuid>` schema; search_path excludes
public. Teardown drops only that generated schema and asserts its absence.
It never drops a database, cleans public, or manages containers.

The Tool pool is `pool_size=1`, `max_overflow=0`, with an initial connection
statement timeout of 2300 ms. Test-only AsyncSession hooks run after the Tool's
real transaction controls and before its financial SELECT. They do not replace
Tool SQL or add writes to application code. One short-lived NullPool observer
connection confirms an active PgSleep in the cancellation test.

Confirmed on local PostgreSQL **17.12** (`server_version_num=170012`):

| Check | Observed result |
| --- | --- |
| All financial tools | Exact NUMERIC, two owners, inclusive dates, bounded results, stable sorting |
| Category remainder | 25 categories, top 20, exact remaining sum/count |
| Real Tool settings, all three tools | `transaction_read_only=on`, `statement_timeout=10s` / 10000 ms |
| Test-harness write inside Tool transaction | SQLSTATE `25006`; original row unchanged |
| Normal transaction after rejected write | Write succeeds |
| Server timeout, harness only | Production value verified first; local 50 ms timeout interrupts pg_sleep(2), SQLSTATE `57014` |
| Application deadline, harness only | 100 ms application limit interrupts sleep while server limit remains 10000 ms |
| Active SQL cancellation | CancelledError propagates; replacement connection works; next Tool succeeds |
| Pool after normal success / SQL error | Same backend PID, read-only off, initial 2300 ms timeout restored |
| Schema teardown | All nine generated schemas verified absent |

Cancellation may invalidate and replace a physical connection; PID equality is
required after ordinary success/server errors, not after cancellation. These
tests establish behavior for the tested driver/server, not for Neon poolers or
every possible network/driver failure. No Neon connection is part of this suite.

### Run without persisting credentials

Run from the repository in ordinary PowerShell. This wrapper prompts for the
local test password without echo, constructs the URL in memory, and passes it
only to the child pytest process. It does not change the parent environment or
write credentials to any file. Do not put a password directly in command history.

```powershell
.\.venv\Scripts\python.exe -B -c "import getpass,os,subprocess,sys; from sqlalchemy.engine import URL; env=os.environ.copy(); env.pop('DATABASE_URL',None); env['LESSON11_TEST_DATABASE_URL']=URL.create('postgresql+asyncpg',username='lesson11_test',password=getpass.getpass('Local test password: '),host='127.0.0.1',port=55433,database='lesson11_tools_test').render_as_string(hide_password=False); sys.exit(subprocess.call([sys.executable,'-B','-m','pytest','-q','-p','no:cacheprovider','--tb=short','-rA','tests/test_chat_tools_postgres.py'],env=env))"
```

The database run initially passed **21 tests** (9 database scenarios and 12
offline endpoint/configuration checks). Together with the improved SQLite/mock
suite: **98 passed, 0 failed, 0 skipped, 451 warnings**. Warnings were displayed,
not hidden by global filters. Test-only writes affect only the generated schema.

Final grouped verification repeated all previous backend regression files plus
the PostgreSQL suite: **341 passed, 0 failed, 0 skipped, 939 warnings** (21.67 s).
The previous 318-test group now contains 320 cases after the two review-related
additions. Separately, running the PostgreSQL file without the dedicated URL
gave **12 passed, 9 skipped, 82 warnings**; those skips are configuration checks,
not evidence that the database scenarios passed.

With the dedicated URL already supplied to the test process, the final command
was:

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --tb=short tests/test_chat_tools_postgres.py tests/test_chat_tools.py tests/test_transactions_api.py tests/test_transaction_post.py tests/test_transaction_delete.py tests/test_transaction_model.py tests/test_ai_analysis.py tests/test_gemini_client.py tests/test_ai_prompt.py tests/test_expense_handler.py
```

### Dependency warning debt

The previous 318-test regression run emitted 840 classified warnings: 838 from
pytest-asyncio's deprecated event-loop policy APIs (Python 3.16 removal), one
Google GenAI `_UnionGenericAlias` warning (Python 3.17 removal), and one Starlette
TestClient warning about the legacy httpx integration. These are dependency
maintenance work; no dependency update or blanket warning filter is included.
Warning counts increase when additional async tests are added.
