# Chat workflow and short-term memory (lesson 11, block 2)

This block provides an injectable graph and one-process memory service. It does
not implement Gemini Chat, a financial tool executor, an HTTP endpoint or UI.
Existing financial tools and AI analysis are unchanged. Use one service per
backend event loop/process; multiple workers cannot share this memory.

## Contracts and graph

```text
START -> model --tool calls--> tools -> model
           |                    |
       final/error             error
           v                    v
         finish --------------> END
```

`ChatModel.generate(tuple[Message, ...]) -> Message` returns a model-role
message. `ToolExecutor.execute(ToolCall, ExecutionContext) -> ToolResult` is
explicit, sequential, and injected. No SDK auto-function calling is present.
The model receives only fresh validated messages, never runtime context.
The executor receives validated arguments plus trusted owner ID, external
thread UUID and the dialogue's random alias key. A future executor can use
these to construct the existing `chat_tools.ToolContext`; it must supply its
session factory itself, not accept it from the model. No DB access occurs here.

Only the three existing read-only tool names are accepted. Full arguments are
validated with the existing PeriodArguments/TopExpensesArguments before a model
reply enters a checkpoint and before execution. Entire batches are validated
before execution. Responses must match the call ID and tool name. There are no
automatic model/tool retries, including node retry policies. Model and tool
attempt counters are independent of LangGraph's recursion_limit=16.

Public service methods are `send(owner_id, message, thread_id=None)`,
`create_thread(owner_id)`, `history(owner_id, thread_id)`, `cleanup()` and
`aclose()`. `send` returns ChatResult(answer, thread_id). Owner ID must come
from authenticated server context. This is not a replacement for require_admin
and does not turn the current single-owner app into multi-user authentication.

## Limits

| Resource | Default maximum |
| --- | --- |
| Model attempts / turn | 3 |
| Tool attempts / turn | 3 |
| Input / final answer | 4000 / 8000 Unicode characters |
| Entire application JSON state | 128 KiB UTF-8 |
| One tool result envelope | 16 KiB UTF-8 |
| One provider signature | 8 KiB decoded |
| Completed turns in current context | 20 |
| Owner / global dialogue count | 5 / 50 |
| Active workflow globally | 1 |
| Idle TTL | 1800 seconds |
| Overall cooperative operation deadline | 90 seconds |
| Individual checkpoint deletion | 2 seconds |

ChatLimits may lower these limits for tests/deployments, not raise them beyond
the approved ceilings. Deadline uses asyncio's monotonic loop clock. Up to two
seconds of the total deadline are reserved for final cleanup, so default compute
can time out at 88 seconds. As with any asyncio timeout, non-cooperative native
code or a dependency that ignores cancellation can exceed the nominal bound.

The JSON budget includes completed turns, current messages, function arguments,
results, encoded signatures, answer, counters and error field. Old completed
turns are removed whole, including tool message sequences. If the current turn
alone exceeds the bound, it fails; it is never reported as a successful empty
turn. Large tool results fail before being checkpointed. This budget does not
measure RAM, serializer overhead, LangGraph metadata, or total checkpoint bytes.
Up to 20 turns are retained, not a promise to retain 20 large turns.

Every model/tools/finish error path uses `error_state` from the last accepted
state, never from a rejected candidate. The error code and updated attempt
counters are included in the size check. If needed, the failed temporary state
drops its in-flight messages as well as old turns to fit a minimal error
envelope; this does not touch the separately published successful thread.
If even that envelope cannot fit, ChatFailure(context_limit) is raised without
returning an oversized node update. The approved minimum context budget is
1024 bytes; tests also exercise the defensive below-minimum helper path.

## Checkpoint ownership and commit

Backend UUIDs index a bounded private registry. Unknown, expired and foreign IDs
all return `thread_not_found`, before checkpoint reads or global recovery.
Supplying an unknown ID never creates a dialogue. Omission creates a new one.
Owner validation is mandatory for send/create/history, including a missing
owner; bool, strings and integers outside positive signed bigint range are
rejected before checkpoint access or entry creation. Only administrative
cleanup has no owner argument. history requires an existing UUID: None or any
other invalid identifier cannot allocate a dialogue or consume quota. Only
create_thread and send without an ID can create one.
Each dialogue stores owner, monotonic last-success/creation time, alias key,
current internal thread, at most one retired internal thread, and active flag.
There are no per-thread lock registries or global alias caches.

For every turn:

1. Recover outstanding deletion and expire idle dialogues before admission.
2. Read only the latest successful context and allocate a fresh internal UUID.
3. Register that temporary UUID for cleanup before the graph can write.
4. Execute the graph with InMemorySaver and validate the completed result.
5. Publish by a synchronous current/retired pointer update without an await.
6. Delete the previous internal thread through public adelete_thread.

Step 5 is the commit point. The external UUID does not change. Failed model/tool
nodes, validation failures, timeouts and pre-commit cancellation leave the prior
successful pointer untouched; the temporary thread is deleted. Each current
thread contains only one bounded workflow's checkpoints. Trimming messages
alone would not remove old checkpoints; thread rotation and deletion do.

InMemorySaver uses JsonPlusSerializer with pickle_fallback=False and an explicit
empty custom-module allowlist. The ChatCheckpointer subclass overrides only the
public put_writes method to replace runner exception values (including
CancelledError) with fixed plain-data failure markers. Node failures themselves
become fixed error codes, not raw exception objects. No private saver storage,
writes or blob structures are accessed by application code.

Checkpoint messages are plain typed dictionaries/lists/scalars. A validated
base64 envelope preserves signature bytes and message ordering for the future
GenAI adapter. Other SDK fields must be consciously mapped into the versioned
contract when that adapter is implemented; arbitrary SDK objects are rejected.
Runtime keys, sessions, headers and exceptions are not message fields. A future
adapter/executor remains responsible for not placing secrets in free text;
semantic secret detection in user-entered strings is not claimed here.

## Cancellation and cleanup failures

One strongly referenced worker owns admission until it terminates. Callers await
it through shield. A caller cancellation during compute cancels the worker once;
the worker then performs bounded cleanup. Cancellation while cleanup is pending
does not cancel that cleanup. Repeated caller cancellation cannot orphan an
unreferenced maintenance task. New requests receive thread_busy/chat_busy until
maintenance finishes. No detached per-request cleanup queues accumulate.

Cancellation after commit does not roll back the successful turn. The caller
may observe cancellation despite successful publication. A cleanup failure
returns `cleanup_failed` with `committed=True` if publication already happened.
The retired ID remains available for bounded recovery; no further workflow is
admitted until deletion succeeds. Repeated failed admissions do not append IDs
or invoke the model. Logs record fixed error code and committed flag only.

Exactly-once delivery is not provided. A future HTTP response may be lost after
commit, so safe automatic client retries require a separate idempotency design.

TTL uses the injectable monotonic clock and never expires active dialogues.
Logical expiry is enforced on lookup. Physical deletion occurs on subsequent
admission or explicit cleanup(), including empty dialogues; an idle process
needs its future lifespan integration to schedule maintenance. aclose() stops
admissions and does not delete registry/checkpoints until the worker has
actually finished. The worker's own terminal cancellation is handled separately
from cancellation of the closing caller. Interrupted aclose propagates caller
cancellation and retains references; admissions remain closed. Call aclose again
after the worker finishes to complete cleanup. Repeating a completed close is
safe. A dependency that delays/ignores cancellation is not forcibly terminated.
A new registry/checkpointer loses all previous memory; no Neon persistence is
used.

## Tracing and offline tests

The app package bootstrap applies the agreed Docker tracing flags before AI
imports, also setting LANGSMITH_TRACING_V2=false and removing inherited tracing
keys/endpoints. Each service worker starts with a fresh contextvars.Context and
an explicitly disabled public LangSmith tracing_context, with no inherited
parent, client, metadata, tags or callbacks. Debug/verbose callbacks are disabled.
No LangSmith clients are created. Caller tracing context is restored afterward.
These policies do not disable an unrelated already-running tracer, constrain
malicious injected Python, or replace network egress restrictions.

New tests use fake adapters and synthetic data. Their socket guard blocks TCP,
UDP sends and DNS, permitting only a helper-created internal loopback socketpair
for Windows asyncio. Its own negative probes are tested separately. It is not
an OS firewall and cannot constrain arbitrary native extensions or unrelated
processes. The bootstrap subprocess installs the same guard before app imports.

Tests cover real checkpoint persistence, rotation and deletion, public pending
write recreation, budgets, owner checks before memory reads, TTL and quotas,
byte limits, signatures, failed nodes, both sides of commit, repeated
cancellation, cleanup failure/recovery, concurrency and inherited tracing.
Review regressions inspect intermediate checkpoints before deletion, including
failed cleanup. They cancel shutdown with a deliberately delayed worker, then
retry shutdown and recreate known checkpoint IDs through public APIs to detect
leftover pending writes. Critical Event waits use a three-second wait_for bound
instead of timing-based sleeps; small workflow deadlines remain test-specific.
Public lookup/deletion and stable checkpoint counts do not prove complete RAM
reclamation by Python's allocator.

## Verification result

After the four review fixes, the grouped offline backend run completed with
**426 passed, 0 failed, 9 skipped, 1703 warnings** in 24.85 s. The focused
graph/memory/tracing run passed **94 tests, 0 failed, 0 skipped, 766 warnings**
in 8.31 s, including 45 additional review cases.
The nine skipped cases are the opt-in PostgreSQL integration scenarios:
LESSON11_TEST_DATABASE_URL and other database opt-ins were explicitly removed
from the test-process environment. They are not counted as passed and no
database/network service was enabled for this run. The remaining old backend
tests use their existing SQLite fixtures, mock SDK transport and fake engines.
Warnings were displayed, not globally filtered: pytest-asyncio's deprecated
loop-policy APIs and Google GenAI's deprecated typing API remain dependency debt.

Regression tests were written and run before changing the faulty application
code. Six behavioral failures reproduced the four reviewed defects: two
oversized-checkpoint cases, send/create with None owner, history with None ID,
and caller-cancelled shutdown. One additional test initially failed because the
new shared error_state helper did not exist yet. The faulty code was never
restored into the working copy. All review cases now pass, including worker-only
cancellation and closing-caller cancellation after publication.

With database opt-ins absent, the command is:

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --tb=short -rs tests/test_chat_graph.py tests/test_chat_memory.py tests/test_tracing_policy.py tests/test_chat_tools.py tests/test_chat_tools_postgres.py tests/test_transactions_api.py tests/test_transaction_post.py tests/test_transaction_delete.py tests/test_transaction_model.py tests/test_ai_analysis.py tests/test_gemini_client.py tests/test_ai_prompt.py tests/test_expense_handler.py
```
