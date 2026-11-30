"""Inspect or export persisted Decision Trace rows."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .schemas import DecisionTrace
from .storage import DEFAULT_DECISION_TRACE_DB, DecisionTraceStore


def _print_trace(trace: DecisionTrace) -> None:
    guard = trace.route_guard_type or "none"
    print(f"Trace: {trace.trace_id}")
    print(f"Conversation: {trace.conversation_id}")
    print(f"Turn: {trace.turn_id}")
    print("Safety:")
    print(f"  rule_hit: {str(trace.safety_rule_hit).lower()}")
    print(f"  rule_ids: {', '.join(trace.safety_rule_ids) or 'none'}")
    print(f"  LLM: {trace.llm_safety_result}")
    print(f"  final: {trace.safety_final_result}")
    print("Routing:")
    print(f"  proposed: {trace.router_proposed_route or 'not_run'}")
    print(f"  guard: {guard}")
    if trace.route_guard_reason:
        print(f"  guard_reason: {trace.route_guard_reason}")
    print(f"  final: {trace.final_route or 'not_run'}")
    print("Validation:")
    print(f"  passed: {trace.validation_passed}")
    print(f"  reason_codes: {', '.join(trace.validation_reason_codes) or 'none'}")
    print("Execution:")
    print(f"  capabilities: {', '.join(trace.final_capabilities) or 'none'}")
    print(f"  tool: {trace.final_tool or 'none'}")
    print(f"  tool_success: {trace.tool_success}")
    print(f"  result_code: {trace.tool_result_code or 'none'}")
    print(f"  deterministic_reply: {str(trace.deterministic_reply_used).lower()}")
    print("Delivery:")
    print(f"  barge_in: {str(trace.barge_in_occurred).lower()}")
    print(f"  delivered: {str(trace.assistant_turn_delivered).lower()}")
    print(f"  cancelled: {str(trace.assistant_turn_cancelled).lower()}")
    print(f"Status: {trace.turn_status}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DECISION_TRACE_DB)
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="list a conversation's traces")
    list_parser.add_argument("--conversation", required=True)

    show_parser = subparsers.add_parser("show", help="show one trace")
    show_parser.add_argument("trace_id")

    export_parser = subparsers.add_parser("export", help="export JSONL to stdout")
    export_parser.add_argument("--conversation", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    store = DecisionTraceStore(args.db)
    if args.command == "show":
        trace = store.get(args.trace_id)
        if trace is None:
            print("Trace not found.")
            return 1
        _print_trace(trace)
        return 0

    traces = store.list_by_conversation(args.conversation)
    if args.command == "export":
        for trace in traces:
            print(json.dumps(trace.to_dict(), ensure_ascii=False, sort_keys=True))
        return 0

    if not traces:
        print("No traces found for this conversation.")
        return 0
    for index, trace in enumerate(traces):
        if index:
            print("\n---\n")
        _print_trace(trace)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
