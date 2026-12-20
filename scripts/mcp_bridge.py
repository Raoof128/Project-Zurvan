#!/usr/bin/env python3
"""Run a single write or evaluation, or serve a read-only claim stream.

The default accepts one JSON object on stdin. With `--claim-reader`,
each request is one line and only claim_show and claim_history are accepted.
Both modes emit one JSON line per request. `ok` indicates a complete reply
and `is_error` carries the outcome of the tool independently of its text.

Writes enter the same `writer=mcp` ledger operation as the Python server.
Opening another operation here would change attribution.

Everything the tools print (memory.py prints "Created <path>") goes to stderr,
because stdout is the reply channel. Eval tools evaluate the PYTHON reference
retriever, and their text says so.
"""
from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

WRITES = {
    "remember": "tool_zurvan_remember",
    "decision_add": "tool_zurvan_decision_add",
    "decision_set_project": "tool_zurvan_decision_set_project",
    "decision_supersede": "tool_zurvan_decision_supersede",
    "claim_add": "tool_zurvan_claim_add",
    "question_add": "tool_zurvan_question_add",
    "claim_supersede": "tool_zurvan_claim_supersede",
    "claim_retract": "tool_zurvan_claim_retract",
}
#: Z2 claim reads served by Python for both servers (no write, no eval prefix).
CLAIM_READS = {
    "claim_show": "tool_zurvan_claim_show",
    "claim_history": "tool_zurvan_claim_history",
}
EVALS = {
    "eval_search": "tool_zurvan_eval_search",
    "validate_gold": "tool_zurvan_validate_gold",
}
EVAL_PREFIX = "Evaluates the Python reference retriever, not this server.\n"


def respond(line: str, *, reads_only: bool) -> int:
    real_stdout = sys.stdout

    def reply(**fields) -> int:
        real_stdout.write(json.dumps(fields) + "\n")
        real_stdout.flush()
        return 0

    try:
        request = json.loads(line or "{}")
    except json.JSONDecodeError as exc:
        return reply(ok=False, error=f"bad request: {exc}")
    if not isinstance(request, dict):
        return reply(ok=False, error="expected a request object")
    tool, args = request.get("tool"), request.get("args", {})
    if not isinstance(tool, str) or not isinstance(args, dict):
        return reply(ok=False, error="expected a tool name and argument object")
    name = WRITES.get(tool) or EVALS.get(tool) or CLAIM_READS.get(tool)
    if name is None or (reads_only and tool not in CLAIM_READS):
        return reply(ok=False, error=f"unknown bridge tool {tool!r}")

    with contextlib.redirect_stdout(sys.stderr):
        try:
            import scripts.mcp_tools as tools

            text = getattr(tools, name)(**args)
        except Exception as exc:  # the Python server would surface this as a tool error
            return reply(ok=False, error=f"{type(exc).__name__}: {exc}")
        # The revision THIS call minted (None when it wrote nothing), not
        # `kr.current()`, which can already include another session's write.
        revision = getattr(tools, "LAST_MINTED_REVISION", None) if tool in WRITES else None
    failed = isinstance(text, tools.ToolFailure)
    if tool in EVALS:
        text = EVAL_PREFIX + text
    return reply(ok=True, text=text, revision=revision, is_error=failed)


def main() -> int:
    if sys.argv[1:] == ["--claim-reader"]:
        # Persistent process only accepts the two read-only operations.
        for line in sys.stdin:
            respond(line, reads_only=True)
        return 0
    return respond(sys.stdin.read(), reads_only=False)


if __name__ == "__main__":
    sys.exit(main())
