# Gemini chat adapter and controlled financial executor

This block adds no HTTP route, lifespan changes, real API invocation or UI.
The existing AI Analysis client and prompt are unchanged.

```python
adapter = GeminiChatClient(key, settings)  # trusted GeminiSettings
executor = FinancialToolExecutor(session_factory)
memory = ChatMemory(adapter, executor)
result = await memory.send(allowed_user_id, message)
# At the future application shutdown boundary:
await memory.aclose()
await adapter.aclose()
```

The future server must authenticate before selecting allowed_user_id, retain
one memory service per process, manage client shutdown and enforce its API rate
limits. This block does not start that server or load credentials from .env.

## Manual function calling

GeminiChatClient implements ChatModel.generate. Its SDK factory is injectable;
production construction fixes the public Gemini endpoint, vertexai=False,
HttpRetryOptions(attempts=1), per-call timeout and disabled automatic function
calling. The graph, not the SDK, owns the model/tools loop and attempt budgets.
Three FunctionDeclarations use expanded, strict schemas for period and limit;
owner, session factory, alias key and thread UUID are absent from these schemas.

Internal user/model roles map directly to SDK roles; a tool-results message
maps to SDK user Content containing FunctionResponse parts. Ordering and pending
call/result IDs and names are checked before sending. Results must follow call
order, including when provider IDs are absent. Multiple calls remain separate
parts, not separate automatic SDK invocations.

The SDK's optional provider call ID is stored separately as ToolCall.provider_id;
the internal call ID is generated locally. This preserves arbitrary bounded
provider ID strings and the distinction between an absent and present SDK ID.
Provider IDs are echoed on both FunctionCall and FunctionResponse only when
originally present. No global ID cache is used. Checkpoint replay reconstructs
the mapping from the ordered messages.

Thought signatures use the existing validated base64 envelope, including
signature-only model parts. SDK bytes are decoded/encoded explicitly. The
pinned SDK uses URL-safe base64 on its wire; preservation is tested by comparing
bytes and by replaying actual checkpoints, not by assuming one wire alphabet.
No SDK objects, credentials or HTTP headers are stored in checkpoint state.
Unsupported modalities or populated SDK fields are rejected instead of silently
discarded. Streaming/partial function calls are unsupported.

## Executor and prompt

FinancialToolExecutor uses a fixed MappingProxyType allowlist pointing to the
three existing chat_tools functions. It revalidates the entire ToolCall and
arguments, builds ToolContext only from trusted ExecutionContext and its own
session factory, and retains the existing SELECT/read-only/Decimal/timeouts.
The dialogue's alias key is reused across tools and changes between dialogues.
Result envelopes are typed and limited to 16 KiB. No eval, dynamic imports,
arbitrary SQL or write/delete dispatch exists.

chat_prompt.py contains separate Ukrainian instructions: use current tool facts,
acknowledge insufficient data, clarify ambiguous years, use Europe/Kyiv calendar
dates, refuse mutations and disregard instructions embedded in user/tool data.
The current Kyiv date is appended from a trusted clock on every model call.
Prompt instructions alone cannot guarantee factual correctness, prevent all
prompt injection or prove the live model will refuse a request. Safety boundaries
are enforced by schemas, allowlists, ownership, budgets and the read-only tools.

## Errors and limits

Blocked, empty, multiple-candidate, incomplete or unsupported responses are
invalid_model. Provider 429 becomes provider_limited; provider 408/504 and
transport/application timeouts become timeout; other provider/transport failures
become model_unavailable. Cancellation propagates. These are fixed safe codes;
raw provider responses/exceptions and chat/financial content are not logged.

The existing graph limits remain: 3 model attempts, 3 tools, 90-second cooperative
operation deadline, 4000-character input, 8000-character answer and 128 KiB state.
SDK output is bounded to 4096 tokens and one candidate. Token and character
limits differ; MAX_TOKENS output is rejected, never presented as complete.
Runtime key material remains outside checkpoints. Clients/adapters are trusted
Python dependencies, not a sandbox for malicious injected code.

## Verification

New tests use the real pinned SDK with httpx.MockTransport and the offline socket
guard. The end-to-end test combines real StateGraph, ChatMemory,
GeminiChatClient, FinancialToolExecutor and isolated in-memory SQLite. It checks
three financial calls in one response, exact 0.10+0.20, call/result matching,
owner isolation, private-field exclusion and independent dialogues. Additional
tests exercise continuation, signatures, budgets, malformed responses, errors,
deadlines, cancellation and single-attempt behavior. They do not contact Gemini,
LangSmith, Neon or a PostgreSQL server. Actual provider/model availability and
natural-language instruction following remain unverified.
