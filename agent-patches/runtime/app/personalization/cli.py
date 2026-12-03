"""Inspect and manually exercise the local LinUCB personalization loop."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from app.health.storage import HealthObservationStore
from app.memory.storage import DEFAULT_MEMORY_DB, MemoryStore

from .context import ContextFeatureBuilder
from .service import DEFAULT_USER_ID, PersonalizationService
from .storage import DEFAULT_PERSONALIZATION_DB, PersonalizationStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_PERSONALIZATION_DB)
    parser.add_argument("--memory-db", type=Path, default=DEFAULT_MEMORY_DB)
    parser.add_argument("--user-id", default=DEFAULT_USER_ID)
    commands = parser.add_subparsers(dest="command", required=True)

    select = commands.add_parser("select", help="select a strategy for chat text")
    select.add_argument("text")
    select.add_argument(
        "--mark-delivered",
        action="store_true",
        help="simulate that the selected strategy appeared in the reply",
    )

    feedback = commands.add_parser("feedback", help="reward the latest delivered strategy")
    feedback.add_argument("text")

    commands.add_parser("status", help="show arm state and interaction history")
    return parser


def _build_service(args: argparse.Namespace) -> PersonalizationService:
    memory_store = MemoryStore(args.memory_db)
    return PersonalizationService(
        store=PersonalizationStore(args.db),
        context_builder=ContextFeatureBuilder(
            memory_store=memory_store,
            health_store=HealthObservationStore(memory_store.db_path),
        ),
        user_id=args.user_id,
    )


async def _run(args: argparse.Namespace) -> int:
    service = _build_service(args)
    if args.command == "select":
        selection = await service.select(args.text)
        if args.mark_delivered:
            await service.mark_delivered(selection.selection_id)
        output = selection.to_dict()
        output["delivery_status"] = (
            "delivered" if args.mark_delivered else "selected"
        )
    elif args.command == "feedback":
        feedback = await service.observe_feedback(args.text)
        output = (
            feedback.to_dict()
            if feedback is not None
            else {"status": "no_pending_delivered_strategy"}
        )
    else:
        output = {
            "arms": [
                {
                    "action": arm.action,
                    "pull_count": arm.pull_count,
                    "reward_sum": arm.reward_sum,
                }
                for arm in service.store.load_arms(user_id=args.user_id)
            ],
            "acceptance_rate": service.store.acceptance_rate(
                user_id=args.user_id
            ),
            "interactions": service.store.list_interactions(user_id=args.user_id),
        }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    return asyncio.run(_run(build_parser().parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
