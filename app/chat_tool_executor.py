"""Explicit financial tool dispatch; trusted runtime context is never model input."""
import asyncio
from types import MappingProxyType

from pydantic import ValidationError

from app import chat_tools
from app.chat_types import ChatFailure, ExecutionContext, ToolCall, ToolResult, serialized_size

ALLOWLIST = MappingProxyType({
    "get_transactions_summary": (chat_tools.PeriodArguments, chat_tools.get_transactions_summary),
    "get_category_totals": (chat_tools.PeriodArguments, chat_tools.get_category_totals),
    "get_top_expenses": (chat_tools.TopExpensesArguments, chat_tools.get_top_expenses),
})


class FinancialToolExecutor:
    def __init__(self, session_factory):
        if not callable(session_factory):
            raise ValueError("Invalid server session factory")
        self.session_factory = session_factory

    async def execute(self, call: ToolCall, context: ExecutionContext) -> ToolResult:
        try:
            call = ToolCall.model_validate(call)
            schema, function = ALLOWLIST[call.name]
            arguments = schema.model_validate(call.arguments)
            # Validated ToolContext enforces trusted internal owner/key/UUID.
            trusted = chat_tools.ToolContext(self.session_factory, context.owner_id,
                                             context.alias_key, context.thread_id)
            kwargs = {"context": trusted}
            if isinstance(arguments, chat_tools.TopExpensesArguments):
                kwargs["limit"] = arguments.limit
            data = await function(arguments.period, **kwargs)
            result = ToolResult(call_id=call.id, name=call.name, data=data)
            if serialized_size(result.model_dump(mode="json")) > 16384:
                raise ChatFailure("tool_result_limit")
            return result
        except asyncio.CancelledError:
            raise
        except ChatFailure:
            raise
        except chat_tools.ToolFailure as error:
            code = {"invalid_parameters": "invalid_tool_data", "timeout": "timeout"}.get(
                error.code, "tool_unavailable")
            raise ChatFailure(code) from None
        except (ValidationError, KeyError, ValueError, TypeError):
            raise ChatFailure("invalid_tool_data") from None
        except Exception:
            raise ChatFailure("tool_unavailable") from None
