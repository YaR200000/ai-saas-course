"""Application bootstrap: disable external tracing before dependent imports."""
from app.tracing_policy import disable_external_tracing

disable_external_tracing()
