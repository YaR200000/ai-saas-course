"""Manual GenAI function calling adapter. No DB objects, callbacks or auto tools."""
from app.tracing_policy import disable_external_tracing

disable_external_tracing()

import asyncio
from copy import deepcopy
from uuid import uuid4

from google import genai
from google.genai import errors, types
import httpx
from pydantic import ValidationError

from app.ai_analysis import KYIV, kyiv_now
from app.chat_prompt import SYSTEM_INSTRUCTION
from app.ai_action_schemas import CreateTransactionAction, UpdateCategoryAction
from app.chat_tools import PeriodArguments, TopExpensesArguments
from app.chat_types import ChatFailure, EncodedBytes, Message, Part, ToolCall, serialized_size
from app.gemini_client import GeminiSettings


def tool_declarations():
    definitions = []
    for name, schema, description in (
        ("create_transaction", CreateTransactionAction, "Лише пропозиція доходу/витрати, без фінансової зміни. Потрібне окреме HTTP-підтвердження користувача."),
        ("update_category", UpdateCategoryAction, "Лише пропозиція зміни категорії однієї операції за явним transaction_id користувача."),
        ("get_transactions_summary", PeriodArguments, "Підсумки доходів та витрат за явний календарний період."),
        ("get_category_totals", PeriodArguments, "До 20 псевдонімів категорій витрат із сумою решти."),
        ("get_top_expenses", TopExpensesArguments, "Найбільші витрати; limit — ціле число 1–10."),
    ):
        document = schema.model_json_schema()
        refs = document.pop("$defs", {})

        def expand(value):
            if isinstance(value, dict):
                if "$ref" in value:
                    return expand(deepcopy(refs[value["$ref"].removeprefix("#/$defs/")]))
                return {key: expand(item) for key, item in value.items()}
            if isinstance(value, list):
                return [expand(item) for item in value]
            return value

        definitions.append(types.FunctionDeclaration(
            name=name, description=description, parameters_json_schema=expand(document)))
    return definitions


def to_contents(messages: tuple[Message, ...]) -> list[types.Content]:
    if not messages or messages[0].role != "user" or messages[-1].role == "model":
        raise ChatFailure("invalid_tool_data")
    contents, pending = [], {}
    for raw in messages:
        message = Message.model_validate(raw)
        if pending and message.role != "tool":
            raise ChatFailure("invalid_tool_data")
        parts = []
        for part in message.parts:
            fields = {}
            if part.text is not None:
                fields["text"] = part.text
            if part.call is not None:
                if part.call.id in pending:
                    raise ChatFailure("invalid_tool_data")
                pending[part.call.id] = part.call
                fields["function_call"] = types.FunctionCall(
                    id=part.call.provider_id, name=part.call.name, args=part.call.arguments)
            if part.result is not None:
                if not pending or next(iter(pending)) != part.result.call_id:
                    raise ChatFailure("invalid_tool_data")
                original = pending.pop(part.result.call_id, None)
                if original is None or original.name != part.result.name:
                    raise ChatFailure("invalid_tool_data")
                fields["function_response"] = types.FunctionResponse(
                    id=original.provider_id, name=original.name, response=part.result.data)
            if part.thought_signature is not None:
                fields["thought_signature"] = part.thought_signature.decode()
            if part.thought:
                fields["thought"] = True
            parts.append(types.Part(**fields))
        contents.append(types.Content(role="user" if message.role == "tool" else message.role, parts=parts))
    if pending:
        raise ChatFailure("invalid_tool_data")
    return contents


def from_response(response) -> Message:
    blocked = response.prompt_feedback and response.prompt_feedback.block_reason
    candidates = response.candidates or []
    if blocked not in (None, types.BlockedReason.BLOCKED_REASON_UNSPECIFIED) or len(candidates) != 1:
        raise ChatFailure("invalid_model")
    candidate = candidates[0]
    if candidate.finish_reason != types.FinishReason.STOP or not candidate.content or candidate.content.role != "model":
        raise ChatFailure("invalid_model")
    parts, provider_ids = [], set()
    for source in candidate.content.parts or []:
        # Fail closed on unsupported modalities/fields; never silently discard
        # provider state required for a faithful continuation.
        populated = source.model_dump(mode="python", exclude_none=True)
        if set(populated) - {"text", "function_call", "thought", "thought_signature"}:
            raise ChatFailure("invalid_model")
        signature = EncodedBytes.encode(source.thought_signature) if source.thought_signature is not None else None
        call = None
        if source.function_call is not None:
            function = source.function_call
            if function.partial_args is not None or function.will_continue is not None:
                raise ChatFailure("invalid_model")
            if function.id is not None:
                if function.id in provider_ids:
                    raise ChatFailure("invalid_model")
                provider_ids.add(function.id)
            call = ToolCall(id=uuid4().hex, provider_id=function.id,
                            name=function.name, arguments=function.args)
        parts.append(Part(text=source.text, call=call, thought=source.thought or False,
                          thought_signature=signature))
    reply = Message(role="model", parts=parts)
    if not any(part.call or (part.text and part.text.strip() and not part.thought) for part in reply.parts):
        raise ChatFailure("invalid_model")
    if serialized_size(reply.model_dump(mode="json")) > 131072:
        raise ChatFailure("context_limit")
    return reply


class GeminiChatClient:
    def __init__(self, key: str, settings: GeminiSettings, *, sdk_factory=genai.Client, now=kyiv_now):
        self.settings, self.now = settings, now
        self.client = sdk_factory(
            api_key=key, vertexai=False,
            http_options=types.HttpOptions(
                base_url="https://generativelanguage.googleapis.com", api_version="v1beta",
                timeout=settings.timeout * 1000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        self.async_client = self.client.aio

    async def aclose(self):
        try:
            await self.async_client.aclose()
        finally:
            self.client.close()

    async def generate(self, messages: tuple[Message, ...]) -> Message:
        try:
            async with asyncio.timeout(self.settings.timeout):
                contents = to_contents(messages)
                prompt = SYSTEM_INSTRUCTION + "\nПоточна дата Europe/Kyiv: " + self.now().astimezone(KYIV).date().isoformat()
                response = await self.async_client.models.generate_content(
                    model=self.settings.model, contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=prompt,
                        tools=[types.Tool(function_declarations=tool_declarations())],
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                        candidate_count=1, max_output_tokens=4096,
                        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
                    ),
                )
                return from_response(response)
        except asyncio.CancelledError:
            raise
        except ChatFailure:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise ChatFailure("timeout") from None
        except errors.APIError as error:
            code = "provider_limited" if error.code == 429 else "timeout" if error.code in (408, 504) else "model_unavailable"
            raise ChatFailure(code) from None
        except (ValidationError, ValueError, TypeError, AttributeError):
            raise ChatFailure("invalid_model") from None
        except Exception:
            raise ChatFailure("model_unavailable") from None
