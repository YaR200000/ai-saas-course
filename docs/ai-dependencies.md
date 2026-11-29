# AI dependency integration

## Requirements and constraints

`requirements.txt` retains the existing direct dependency ranges and adds
`langgraph==1.2.24` and `langgraph-checkpoint==4.3.2`. The checkpointer is direct
because the next backend block will import InMemorySaver. LangChain Core,
LangGraph SDK/prebuilt and LangSmith are transitive dependencies, pinned in
`constraints-runtime.txt`, not independently enabled integrations.

The constraints file contains 68 approved runtime pins: the runtime portion of
the existing environment plus the 18 approved laboratory additions. It is not a
copy of pip freeze. No pytest, pytest-asyncio, tiktoken, detect-secrets or pip is
added to production requirements. `requirements-dev.txt` continues to include
runtime requirements and consequently inherits their constraints.

Versions were checked against the immutable laboratory materials outside the
repository: baseline.txt, resolved-requirements.txt, resolver.json and the
13-passed compatibility report in
`compat-run-20261129T121213Z-67f3c983eb124005ba05bdc9b53aa58e`.
The Windows working environment still has its original 60 packages; dependency
installation is a separate, manual action, not part of these file changes.

## Manual Windows installation

The prepared installer belongs outside the repository:

```powershell
& 'C:\Users\Шостак\ai-saas-langgraph-lab\install-project-langgraph.ps1'
```

Review it before running. It requires the exact project Python 3.14.10, branch
`ai/memory-tools`, HEAD `e2f1eac3a227d273a34731397363fbf3636cf215`, the original
60-package baseline, and the approved requirements/constraints. It is an
initial integration script, not an idempotent environment maintenance command:
after successful installation its baseline guard deliberately refuses a rerun.

The script rejects additional requirement includes, indexes, direct URLs,
editable/local packages, unexpected dependencies and modified laboratory
materials. Pip configuration is disabled for its child processes. Online steps
use only official PyPI and wheels, without disabling TLS.

It checks a resolver dry-run before modifying the working environment. It then
downloads all 18 new wheels with the SHA256 values in the approved laboratory
resolver report and verifies their hashes and package metadata locally.
Installation is offline from that wheel directory with hash checking. The
offline install uses `--no-deps` only after a full dependency-resolving dry-run
and baseline pip check; all required additions are explicitly enumerated.
This avoids asking pip to change existing dependencies during installation.
Final checks require exactly 78 approved packages, pip check and import-only
verification of LangGraph, StateGraph, InMemorySaver and Google GenAI.

Diagnostics (before/after package inventories, pip reports, hash manifests,
downloaded wheels and step statuses) are kept in a unique `install-check-*`
directory under the laboratory directory. No diagnostic artifacts or account
credentials are written into the repository. Arbitrary pip stderr is not copied
into the summary. Do not run other package-management operations concurrently.

The script never performs an automatic downgrade, uninstall or rollback.
A failure after installation begins can leave a partial installation; inspect
the preserved after-snapshot rather than assuming the environment is unchanged.
The shell/process environment is not permanently changed.

## Docker

Docker copies both requirements and constraints before installation. The
requirements include applies the same runtime pins during future builds.
Installation uses official PyPI, wheels only and pip check. The base image is
still `python:3.12-slim`, as agreed; no build was run for this change.

Local metadata permits Python 3.12 and gives the same runtime dependency names
for Linux, but this does not prove Linux wheel availability or successful Docker
execution. The installer wheel hashes are Windows laboratory artifacts and
must not be reused as a Linux wheel lock. Docker uses version pins, not a
platform-specific hash lock. Its mutable base tag also prevents a claim of
byte-for-byte image reproducibility. A future approved build must verify these
platform assumptions; missing wheels cause a failure instead of a source build.

No other Dockerfile or CI install configuration was found during preparation.
The existing compose service builds this Dockerfile. Root-level manual
`pip install -r requirements.txt` also resolves the adjacent constraints file.

## Tracing policy

Installing `langsmith` does not itself demonstrate that tracing is active.
The Docker image supplies these defaults:

```text
LANGSMITH_TRACING=false
LANGCHAIN_TRACING=false
LANGCHAIN_TRACING_V2=false
LANGSMITH_OTEL_ENABLED=false
OTEL_SDK_DISABLED=true
OTEL_TRACES_EXPORTER=none
OTEL_METRICS_EXPORTER=none
OTEL_LOGS_EXPORTER=none
```

The installer applies the same settings only to its verification subprocesses
and removes LangSmith/LangChain API keys and endpoints from their environment.
It imports libraries without constructing clients or invoking external APIs.

Docker ENV values can be overridden by runtime configuration. They do not
prevent explicit callbacks, client code, or another process from transmitting
data. Python bootstrap enforcement now lives in `app/__init__.py` and
`app/tracing_policy.py`, with isolated chat worker contexts and policy tests;
see `docs/chat-memory.md`. Avoid passing tracing credentials or callbacks.
Use network egress restrictions where an actual transmission
boundary is required; environment flags are not a firewall.
