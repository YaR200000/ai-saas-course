"""Structural invariants, not a claim about live LLM instruction following.

Instruction meaning is reviewed by humans; mocks cannot prove prose quality.
"""
import ast
from pathlib import Path

from app import ai_prompt, gemini_client


def test_prompt_module_is_only_documentation_and_a_literal_instruction():
    tree = ast.parse(Path(ai_prompt.__file__).read_text(encoding="utf-8"))
    documentation, assignment = tree.body
    assert isinstance(documentation, ast.Expr)
    assert isinstance(documentation.value, ast.Constant)
    assert isinstance(documentation.value.value, str)
    assert isinstance(assignment, ast.Assign)
    assert len(assignment.targets) == 1
    assert isinstance(assignment.targets[0], ast.Name)
    assert assignment.targets[0].id == "SYSTEM_INSTRUCTION"
    instruction = ast.literal_eval(assignment.value)
    assert isinstance(instruction, str) and instruction.strip()
    assert instruction == ai_prompt.SYSTEM_INSTRUCTION


def test_transport_uses_the_instruction_from_the_dedicated_module():
    assert gemini_client.SYSTEM_INSTRUCTION is ai_prompt.SYSTEM_INSTRUCTION
