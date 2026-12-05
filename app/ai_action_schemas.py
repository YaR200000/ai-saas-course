"""Versioned action contracts. No authority or execution comes from model text."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas import TransactionCreate

ACTION_TYPES = frozenset({"create_transaction", "update_category"})


class CreateTransactionAction(TransactionCreate):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    @field_validator("amount", mode="before", json_schema_input_type=str)
    @classmethod
    def decimal_text_schema(cls, value):
        # Inherit the exact TransactionCreate validator; expose its text-only
        # input to Gemini rather than Pydantic Decimal's default number|string.
        return value


class UpdateCategoryAction(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    transaction_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    category: str

    @field_validator("transaction_id")
    @classmethod
    def identifier(cls, value):
        if int(value) > 2**63 - 1:
            raise ValueError("Invalid transaction ID")
        return value

    @field_validator("category", mode="before")
    @classmethod
    def category_text(cls, value):
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100 or "\x00" in value:
            raise ValueError("Invalid category")
        return value.strip()


def action_payload(name, payload, version=1):
    if type(version) is not int or version != 1 or name not in ACTION_TYPES:
        raise ValueError("Unsupported action contract")
    schema = CreateTransactionAction if name == "create_transaction" else UpdateCategoryAction
    return schema.model_validate(payload)


def normalized_payload(name, payload):
    data = action_payload(name, payload)
    result = data.model_dump(mode="json")
    if name == "create_transaction":
        result["amount"] = format(data.amount, ".2f")
    return result


class ActionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_id: UUID
    action_type: Literal["create_transaction", "update_category"]
    status: Literal["pending", "confirmed", "cancelled", "failed"]
    payload_version: int
    payload: dict
    before: dict | None
    result: dict | None
    created_at: datetime
    expires_at: datetime
    resolved_at: datetime | None
    error_code: str | None
