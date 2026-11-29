"""Process defaults before AI imports; scoped context isolation happens per run."""
import os
from contextlib import contextmanager

TRACING_SETTINGS = {
    "LANGSMITH_TRACING": "false", "LANGSMITH_TRACING_V2": "false",
    "LANGCHAIN_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
    "LANGSMITH_OTEL_ENABLED": "false", "OTEL_SDK_DISABLED": "true",
    "OTEL_TRACES_EXPORTER": "none", "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
}


def disable_external_tracing():
    # No values are inspected, displayed or logged.
    os.environ.update(TRACING_SETTINGS)
    for name in (
        "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY", "LANGSMITH_ENDPOINT",
        "LANGCHAIN_ENDPOINT", "LANGCHAIN_HANDLER", "LANGSMITH_RUNS_ENDPOINTS",
        "OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
    ):
        os.environ.pop(name, None)


@contextmanager
def untraced():
    """Use inside a fresh contextvars.Context; never accept caller callbacks."""
    disable_external_tracing()
    from langchain_core.globals import set_debug, set_verbose
    from langsmith.run_helpers import tracing_context

    set_debug(False)
    set_verbose(False)
    with tracing_context(enabled=False, parent=False, client=None, replicas=[],
                         tags=[], metadata={}, inherit_parent_tags_and_metadata=False):
        yield
