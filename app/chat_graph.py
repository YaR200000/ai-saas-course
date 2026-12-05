"""Controlled model -> tools -> model graph; adapters are injected, never auto-run."""
from app.tracing_policy import disable_external_tracing

disable_external_tracing()

import asyncio
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import RetryPolicy
from pydantic import ValidationError

from app.chat_tools import PeriodArguments, TopExpensesArguments
from app.ai_action_schemas import ACTION_TYPES, CreateTransactionAction, UpdateCategoryAction, normalized_payload
from app.chat_types import (ChatFailure, ChatLimits, ChatModel, ExecutionContext,
                            Message, Part, ToolExecutor, ToolResult, serialized_size)


def tool_schema(name):
    return {"create_transaction": CreateTransactionAction, "update_category": UpdateCategoryAction,
            "get_top_expenses": TopExpensesArguments, "get_transactions_summary": PeriodArguments,
            "get_category_totals": PeriodArguments}[name]


class ChatState(TypedDict):
    intents: list[dict]
    turns: list[list[dict]]
    messages: list[dict]
    model_calls: int
    tool_calls: int
    answer: str
    error: str


def bounded_state(state: ChatState, limits: ChatLimits) -> ChatState:
    state = dict(state)
    state["turns"] = list(state["turns"][-limits.completed_turns:])
    while serialized_size(state) > limits.context_bytes and state["turns"]:
        state["turns"].pop(0)
    if serialized_size(state) > limits.context_bytes:
        raise ChatFailure("context_limit")
    return state


def error_state(state: ChatState, code: str, limits: ChatLimits, **attempts) -> ChatState:
    """Bound errors from the last accepted state, never a rejected candidate.

    A failed temporary workflow may drop its in-flight messages if the error
    envelope itself needs space. The published successful thread is untouched.
    If even the minimal envelope cannot fit, raise without returning a write.
    """
    safe = {**state, **attempts, "answer": "", "error": code}
    try:
        return bounded_state(safe, limits)
    except ChatFailure:
        return bounded_state({**safe, "turns": [], "messages": []}, limits)


def initial_state(turns, message: str, limits: ChatLimits) -> ChatState:
    user = Message(role="user", parts=[Part(text=message)])
    return bounded_state(dict(turns=turns, messages=[user.model_dump(mode="json")],
                              intents=[], model_calls=0, tool_calls=0, answer="", error=""), limits)


def build_chat_graph(model: ChatModel, executor: ToolExecutor, saver, limits: ChatLimits):
    async def model_node(state):
        if state["model_calls"] >= limits.model_calls:
            return error_state(state, "model_budget", limits)
        count = state["model_calls"] + 1
        try:
            # New validated objects: the adapter cannot mutate checkpoint state.
            messages = tuple(Message.model_validate(item) for turn in state["turns"] for item in turn)
            messages += tuple(Message.model_validate(item) for item in state["messages"])
            reply = Message.model_validate(await model.generate(messages))
            if reply.role != "model":
                raise ChatFailure("invalid_model")
            ids = [part.call.id for part in reply.parts if part.call]
            previous = {part["call"]["id"] for item in state["messages"]
                        for part in item["parts"] if part.get("call")}
            if len(set(ids)) != len(ids) or previous.intersection(ids):
                raise ChatFailure("invalid_model")
            for part in reply.parts:
                if part.call:
                    schema = tool_schema(part.call.name)
                    schema.model_validate(part.call.arguments)
            candidate = {**state, "model_calls": count,
                         "messages": state["messages"] + [reply.model_dump(mode="json")]}
            return bounded_state(candidate, limits)
        except asyncio.CancelledError:
            raise
        except ChatFailure as error:
            return error_state(state, error.code, limits, model_calls=count)
        except (ValidationError, ValueError, TypeError):
            return error_state(state, "invalid_model", limits, model_calls=count)
        except Exception:
            return error_state(state, "model_unavailable", limits, model_calls=count)

    async def tools_node(state, runtime: Runtime[ExecutionContext]):
        calls = [part.call for part in Message.model_validate(state["messages"][-1]).parts if part.call]
        if len(calls) > limits.tool_calls - state["tool_calls"]:
            return error_state(state, "tool_budget", limits)
        count, parts = state["tool_calls"], []
        intents = list(state["intents"])
        try:
            # Validate the entire batch before the first execution.
            for call in calls:
                schema = tool_schema(call.name)
                schema.model_validate(call.arguments)
            for call in calls:
                count += 1  # Count actual attempts, including failed calls.
                if call.name in ACTION_TYPES:
                    intents.append({"action_type": call.name, "payload": normalized_payload(call.name, call.arguments)})
                result = ToolResult.model_validate(await executor.execute(call, runtime.context))
                if result.call_id != call.id or result.name != call.name:
                    raise ChatFailure("invalid_tool_result")
                data = result.model_dump(mode="json")
                if serialized_size(data) > 16384:
                    raise ChatFailure("tool_result_limit")
                parts.append(Part(result=result))
                # Bound even an intermediate batch before invoking more tools.
                batch = Message(role="tool", parts=parts).model_dump(mode="json")
                bounded_state({**state, "messages": state["messages"] + [batch], "tool_calls": count, "intents": intents}, limits)
            batch = Message(role="tool", parts=parts).model_dump(mode="json")
            return bounded_state({**state, "messages": state["messages"] + [batch], "tool_calls": count, "intents": intents}, limits)
        except asyncio.CancelledError:
            raise
        except ChatFailure as error:
            return error_state(state, error.code, limits, tool_calls=count)
        except ValidationError:
            return error_state(state, "invalid_tool_data", limits, tool_calls=count)
        except Exception:
            return error_state(state, "tool_unavailable", limits, tool_calls=count)

    async def finish(state):
        if state["error"]:
            return error_state(state, state["error"], limits)
        answer = "".join(part.text or "" for part in Message.model_validate(
            state["messages"][-1]).parts if not part.thought)
        if not answer.strip():
            return error_state(state, "invalid_model", limits)
        if len(answer) > 8000:
            return error_state(state, "answer_limit", limits)
        candidate = {**state, "turns": state["turns"] + [state["messages"]], "messages": [], "answer": answer}
        # Never discard the just-completed turn merely to report success.
        candidate["turns"] = candidate["turns"][-limits.completed_turns:]
        while serialized_size(candidate) > limits.context_bytes and len(candidate["turns"]) > 1:
            candidate["turns"].pop(0)
        if serialized_size(candidate) > limits.context_bytes:
            return error_state(state, "context_limit", limits)
        return candidate

    def route(state):
        if state["error"]:
            return "finish"
        return "tools" if any(part.get("call") for part in state["messages"][-1]["parts"]) else "finish"

    builder = StateGraph(ChatState, context_schema=ExecutionContext)
    for name, node in (("model", model_node), ("tools", tools_node), ("finish", finish)):
        builder.add_node(name, node, retry_policy=RetryPolicy(max_attempts=1))
    builder.add_edge(START, "model")
    builder.add_conditional_edges("model", route, {"tools": "tools", "finish": "finish"})
    builder.add_conditional_edges("tools", lambda state: "finish" if state["error"] else "model",
                                  {"model": "model", "finish": "finish"})
    builder.add_edge("finish", END)
    return builder.compile(checkpointer=saver)
