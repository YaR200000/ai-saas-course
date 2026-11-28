"""Offline cl100k_base comparisons; JSON on stdout, no Gemini or DB calls.

Only the first encoding load may download tokenizer data. Warm its cache before
an offline run. Both historical instructions are read from fixed Git commits.
"""
import ast
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BASELINE = "9914b93ed10a8096dce43041984ff6ce33bff1c6"
FIRST_COMMIT = "fbe4a5bf8f5253ebf0d12ae33fe4b5911842bc63"
ENCODING = "cl100k_base"
END = date(2026, 11, 23)
START = END - timedelta(days=29)

class ComparisonError(Exception):
    """A safe, actionable CLI error."""


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def git_text(*args):
    try:
        return subprocess.check_output(
            ["git", *args], cwd=ROOT, stderr=subprocess.DEVNULL,
        ).decode("utf-8")
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        raise ComparisonError("Git read failed: ensure Git and the baseline object are available locally.") from None


def literal_instruction(source):
    """Parse a literal assignment without importing or executing any source."""
    try:
        tree = ast.parse(source)
        assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id == "SYSTEM_INSTRUCTION"
                               for target in node.targets)]
        if len(assignments) != 1:
            raise ValueError
        value = ast.literal_eval(assignments[0].value)
        if not isinstance(value, str) or not value.strip():
            raise ValueError
        return value
    except (SyntaxError, ValueError, TypeError):
        raise ComparisonError("Baseline must contain one literal, nonempty SYSTEM_INSTRUCTION.") from None


def baseline_instruction():
    return literal_instruction(git_text("show", f"{BASELINE}:app/gemini_client.py"))


def first_commit_instruction():
    return literal_instruction(git_text("show", f"{FIRST_COMMIT}:app/ai_prompt.py"))


def load_encoding():
    try:
        import tiktoken
    except ImportError:
        raise ComparisonError("Install the pinned tiktoken from requirements-dev.txt in .venv.") from None
    try:
        return tiktoken.get_encoding(ENCODING)
    except Exception:
        raise ComparisonError("Cannot load cl100k_base: allow its initial download or prewarm the tokenizer cache.") from None


def synthetic_transactions(count, kind="mixed"):
    if count < 0 or kind not in {"mixed", "income", "expense"}:
        raise ValueError("Invalid synthetic dataset parameters")
    records = []
    for index in range(1, count + 1):
        transaction_type = ("income" if index % 5 == 0 else "expense") if kind == "mixed" else kind
        records.append(dict(
            id=str(index), type=transaction_type,
            amount=format(Decimal(10000 + index * 137) / 100, ".2f"),
            category=f"synthetic_category_{(index - 1) % 7 + 1}",
            description=f"Вигадана операція {index}",
            date=(START + timedelta(days=(index - 1) % 30)).isoformat(), currency="UAH",
        ))
    return records


def aggregate(records):
    # Reuse production's pure aliasing/serialization, never load_financial_snapshot.
    from app.ai_analysis import FinancialSnapshot
    from app.schemas import AiExpenseCategory

    totals = {"income": Decimal(0), "expense": Decimal(0)}
    counts = {"income": 0, "expense": 0}
    expenses = defaultdict(Decimal)
    for item in records:
        if not START.isoformat() <= item["date"] <= END.isoformat():
            continue
        kind, amount = item["type"], Decimal(item["amount"])
        totals[kind] += amount
        counts[kind] += 1
        if kind == "expense":
            expenses[item["category"]] += amount
    top = sorted(expenses.items(), key=lambda item: (-item[1], item[0]))[:5]
    categories = [AiExpenseCategory(
        category=name, amount=format(amount, ".2f"),
        share_percent=format((amount * 100 / totals["expense"]).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f"),
    ) for name, amount in top]
    facts = dict(period_start=START, period_end=END, currency="UAH",
                 transaction_count=sum(counts.values()),
                 total_income=format(totals["income"], ".2f"),
                 total_expense=format(totals["expense"], ".2f"),
                 balance=format(totals["income"] - totals["expense"], ".2f"))
    other = totals["expense"] - sum((amount for _, amount in top), Decimal(0))
    return FinancialSnapshot(facts, categories, counts["income"], counts["expense"],
                             format(other, ".2f")).gemini_payload()


def difference(before, after):
    if before <= 0:
        raise ValueError("A positive baseline is required")
    return dict(delta=before - after,
                percent=format((Decimal(before - after) * 100 / before).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f"))


def compare_instructions(before, after, payload_text, schema_text, count):
    p, j = count(payload_text), count(schema_text)
    old_s, new_s = count(before), count(after)
    return dict(before=dict(S=old_s, P=p, J=j, E=old_s + p + j),
                after=dict(S=new_s, P=p, J=j, E=new_s + p + j),
                instruction=difference(old_s, new_s),
                full_input=difference(old_s + p + j, new_s + p + j),
                payload_sha256=digest(payload_text), schema_sha256=digest(schema_text))


def build_report(encoding):
    from app.ai_prompt import SYSTEM_INSTRUCTION
    from app.schemas import GeminiAnalysis

    old = baseline_instruction()
    first = first_commit_instruction()
    schema_source = git_text("show", f"{BASELINE}:app/schemas.py")
    if schema_source != (ROOT / "app/schemas.py").read_text(encoding="utf-8"):
        raise ComparisonError("Schema source differs from lesson 9; isolate that change before comparing prompts.")
    schema = compact(GeminiAnalysis.model_json_schema())
    count = lambda text: len(encoding.encode(text, disallowed_special=()))
    report = dict(metadata=dict(
        baseline=BASELINE, first_commit=FIRST_COMMIT, head=git_text("rev-parse", "HEAD").strip(),
        python=platform.python_version(), tiktoken=version("tiktoken"),
        pydantic=version("pydantic"), encoding=ENCODING,
        baseline_instruction_sha256=digest(old), current_instruction_sha256=digest(SYSTEM_INSTRUCTION),
        first_commit_instruction_sha256=digest(first),
        schema_sha256=digest(schema), period_start=START.isoformat(), period_end=END.isoformat(),
        serialization='ensure_ascii=False,separators=(",",":")',
        note="cl100k_base estimates, not Gemini billing; E is a component sum, not a wire token count.",
    ), instructions=dict(baseline=count(old), first_commit=count(first), final=count(SYSTEM_INSTRUCTION),
                         baseline_to_first=difference(count(old), count(first)),
                         baseline_to_final=difference(count(old), count(SYSTEM_INSTRUCTION)),
                         first_to_final=difference(count(first), count(SYSTEM_INSTRUCTION))),
        aggregation=[], prompts=[], empty_history=dict(
        transaction_count=0, gemini_called=False, sent_tokens=0,
        note="Configured AI returns a local response; a limiter attempt is still consumed."))
    overhead = count(old) + count(schema)
    for size in (10, 100, 1000):
        records = synthetic_transactions(size)
        raw, summary = compact(records), compact(aggregate(records))
        r, a = count(raw), count(summary)
        report["aggregation"].append(dict(
            operations=size, raw=r, aggregate=a, payload=difference(r, a),
            full_before=overhead + r, full_after=overhead + a,
            full_input=difference(overhead + r, overhead + a)))
    for name, size, kind in (("ordinary", 100, "mixed"), ("one", 1, "mixed"),
                             ("expense_only", 100, "expense"), ("income_only", 100, "income"),
                             ("large", 1000, "mixed")):
        payload = compact(aggregate(synthetic_transactions(size, kind)))
        report["prompts"].append(dict(scenario=name, operations=size,
            **compare_instructions(old, SYSTEM_INSTRUCTION, payload, schema, count),
            initial_comparison=compare_instructions(old, first, payload, schema, count),
            first_commit_comparison=compare_instructions(first, SYSTEM_INSTRUCTION, payload, schema, count)))
    return report


def main():
    try:
        report = build_report(load_encoding())
    except ComparisonError as error:
        print(str(error), file=sys.stderr)
        return 1
    except ImportError:
        print("Missing project dependencies; use the prepared .venv.", file=sys.stderr)
        return 1
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
