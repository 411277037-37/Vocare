"""Coordinate pending-message extraction, scoring, and atomic persistence."""

from __future__ import annotations

import logging
import json
import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.health.storage import HealthObservationStore
from app.reminders.parser import DEFAULT_TIMEZONE, latest_named_day

from .extractor import MemoryExtractionError, extract_candidate_memories
from .context import mentions_photo
from .scorer import calculate_memory_score, refuses_memory, ground_candidate, confirmation_response
from .save_blocks import preference_reversal
from .semantic import MemorySemanticRetriever, relation_query_texts, is_memory_irrelevant_request
from .storage import (
    CONFIDENCE_RANK,
    DEFAULT_MATCHING_LIMIT,
    MemoryStore,
    updated_content_confidence,
)
from .transcript import format_conversation, parse_conversation


logger = logging.getLogger(__name__)

RETRIEVAL_MODE_BOUNDED = "bounded"
RETRIEVAL_MODE_SEMANTIC = "semantic"
RETRIEVAL_MODE_FALLBACK = "semantic_fallback"


@dataclass(frozen=True, slots=True)
class MemoryExtractionSummary:
    source_count: int
    candidate_count: int
    stored_count: int
    rejected_count: int
    stored_row_ids: tuple[int, ...]
    new_count: int
    update_count: int
    conflict_count: int
    expired_count: int
    health_observation_count: int
    # Relation-retrieval observability. `relation_candidate_count` is the total
    # number of existing memories handed to the LLM across every source: it is
    # the value that must stay bounded as the store grows.
    relation_candidate_count: int = 0
    semantic_retrieval_count: int = 0
    semantic_fallback_count: int = 0
    embedding_index_failure_count: int = 0


@dataclass(frozen=True, slots=True)
class _RelationContext:
    memories: list[dict[str, Any]]
    mode: str
    input_excluded: bool = False


@dataclass(frozen=True, slots=True)
class MemorySourceTurn:
    """Original evidence and timestamp for one turn in an extraction batch.

    `reminder_id`/`reminder_operation` are set when a reminder tool committed
    in this turn, so its event memories follow that reminder's later changes.
    """

    source_text: str
    observed_at: datetime
    reminder_id: int | None = None
    reminder_operation: str | None = None
    photo_id: str | None = None
    assistant_context: str | None = None


# 2026-12-03 final research D-6: in a photo conversation the same recounted past (「這張是我以前帶學生去阿里山拍的」)
# came back as a fact or a life story (stored, persistence 2) or as a past event with persistence 0 (total 3, not
# stored): 2, 0, 1, 2 and 2 of 2 sentences over five runs. A past event told about one's own photo is a life story;
# it is kept as one and linked to the photo. Plans (下次、打算…) and events still ahead are left as events.
_PAST_NARRATIVE = re.compile(r"以前|從前|当年|當年|那時|那天|那年|那次|小時候|年輕|當時|曾經|過去|以早|細漢")
_FUTURE_PLAN = re.compile(r"下次|下回|明天|後天|下週|下禮拜|下星期|下個月|明年|之後|以後|打算|準備|計畫|計劃|想要|要去|會去")


def _photo_story(candidate: dict[str, Any], source_turn: "MemorySourceTurn | None", evidence: str) -> dict[str, Any]:
    if source_turn is None or source_turn.photo_id is None or candidate.get("type") != "event":
        return candidate
    text = f"{candidate.get('content', '')}\n{evidence}"
    if _FUTURE_PLAN.search(text) or not _PAST_NARRATIVE.search(text):
        return candidate
    event_time = candidate.get("event_time")
    if event_time:
        try:
            if datetime.fromisoformat(str(event_time).replace("Z", "+00:00")) > source_turn.observed_at:
                return candidate
        except (TypeError, ValueError):
            return candidate
    story = dict(candidate)
    story.update(type="life_story", event_time=None,
                 persistence={**(candidate.get("persistence") or {}), "score": 2,
                              "reason": "a past event told about one's own photo is a life story"})
    return story


def _related_memories(
    source_text: str,
    *,
    store: MemoryStore,
    retriever: MemorySemanticRetriever | None,
    connection: sqlite3.Connection,
    matching_limit: int,
    now: datetime,
    queries: list[str] | None = None,
) -> _RelationContext:
    """Shortlist the memories the LLM should compare this source against.

    Semantic retrieval is a narrowing optimization, never a correctness gate:
    any failure degrades to the previous bounded recency window instead of
    silently comparing against nothing.
    """
    queries = relation_query_texts(source_text) if queries is None else queries
    if not queries:
        # Deliberately excluded task-only input is not an embedding failure.
        # Never resurrect irrelevant memories through the recency fallback.
        return _RelationContext(
            [], RETRIEVAL_MODE_SEMANTIC if retriever is not None else RETRIEVAL_MODE_BOUNDED,
            input_excluded=True,
        )
    if retriever is None:
        return _RelationContext(
            store.retrieve_for_matching(limit=matching_limit, connection=connection, now=now),
            RETRIEVAL_MODE_BOUNDED,
        )
    try:
        matches = retriever.search(
            queries,
            connection=connection,
            now=now,
        )
    except Exception as exc:
        logger.warning(
            "Memory semantic retrieval failed (%s: %s); falling back to the "
            "bounded %d-row recency window for relation matching.",
            type(exc).__name__,
            exc,
            matching_limit,
        )
        return _RelationContext(
            store.retrieve_for_matching(limit=matching_limit, connection=connection, now=now),
            RETRIEVAL_MODE_FALLBACK,
        )
    return _RelationContext(
        [match.memory for match in matches],
        RETRIEVAL_MODE_SEMANTIC,
    )


def _merge_staged_memories(
    memories: list[dict[str, Any]],
    staged: dict[int, dict[str, Any]],
    inactive_ids: set[int],
) -> list[dict[str, Any]]:
    """Overlay accepted-but-uncommitted rows for later sources in one batch."""
    visible_staged = [
        memory
        for memory_id, memory in reversed(tuple(staged.items()))
        if memory_id not in inactive_ids
    ]
    staged_ids = set(staged)
    return visible_staged + [
        memory
        for memory in memories
        if int(memory["id"]) not in staged_ids
        and int(memory["id"]) not in inactive_ids
    ]


def _stage_candidate(
    candidate: dict[str, Any],
    total_score: int,
    source_text: str,
    *,
    staged: dict[int, dict[str, Any]],
    visible_memories: list[dict[str, Any]],
    inactive_ids: set[int],
    next_provisional_id: int,
) -> int:
    """Update the in-memory batch view and return the next provisional ID."""
    relation = candidate.get("relation", "new")
    target_id = candidate.get("target_memory_id")
    by_id = {int(memory["id"]): memory for memory in visible_memories}

    if relation == "new":
        memory_id = next_provisional_id
        next_provisional_id -= 1
    else:
        if type(target_id) is not int or target_id not in by_id:
            raise ValueError(
                f"{relation} target_memory_id does not reference the current batch view"
            )
        if by_id[target_id]["type"] != candidate["type"]:
            raise ValueError(f"{relation} target_memory_id must have the same memory type")
        if relation == "update":
            memory_id = target_id
        elif relation == "conflict":
            inactive_ids.add(target_id)
            memory_id = next_provisional_id
            next_provisional_id -= 1
        else:
            raise ValueError(f"Invalid memory relation: {relation!r}")

    previous = by_id.get(memory_id, {})
    retained_confidence = max(
        (str(previous.get("confidence", candidate["confidence"])), candidate["confidence"]),
        key=CONFIDENCE_RANK.__getitem__,
    )
    staged[memory_id] = {
        **previous,
        "id": memory_id,
        "type": candidate["type"],
        "content": candidate["content"],
        "source_text": source_text,
        "personalization": candidate["personalization"]["score"],
        "future_relevance": candidate["future_relevance"]["score"],
        "persistence": candidate["persistence"]["score"],
        "total_score": max(int(previous.get("total_score", 0)), total_score),
        "confidence": retained_confidence,
        "content_confidence": (
            updated_content_confidence(previous, candidate)
            if previous else candidate["confidence"]
        ),
        "sensitive": candidate["sensitive"],
        "status": "active",
        "relation": relation,
        "event_time": candidate.get("event_time"),
    }
    inactive_ids.discard(memory_id)
    return next_provisional_id


def _named_day_until(candidate: dict[str, Any], user_text: str, said_at: datetime) -> datetime | None:
    """The midnight ending the day after a day named in the person's words.

    Only for an event the extractor could not give an hour (event_time null),
    such as "下週三要回診". The day is read as reminders read it, from when it
    was said rather than when the batch is extracted.
    """
    if candidate.get("type") != "event" or candidate.get("event_time") is not None:
        return None
    day = latest_named_day(user_text, said_at)
    if day is None:
        return None
    return datetime.combine(day + timedelta(days=2), time(), tzinfo=ZoneInfo(DEFAULT_TIMEZONE))


def extract_pending_memories(
    source_texts: Iterable[str],
    *,
    store: MemoryStore,
    extractor: Callable[..., list[dict[str, Any]]] = extract_candidate_memories,
    now: datetime | None = None,
    retriever: MemorySemanticRetriever | None = None,
    matching_limit: int = DEFAULT_MATCHING_LIMIT,
    source_turns: tuple[MemorySourceTurn, ...] | None = None,
    outbox_ids: tuple[str, ...] | None = None,
) -> MemoryExtractionSummary:
    """Relate slow inputs outside SQLite, then apply one short atomic batch."""
    sources = [text.strip() for text in source_texts if text.strip()]
    resolved_now = now or datetime.now().astimezone()
    if resolved_now.tzinfo is None or resolved_now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if source_turns is None and len(sources) == 1:
        transcript = parse_conversation(sources[0])
        if transcript:
            source_turns = tuple(MemorySourceTurn(
                turn["user_text"], resolved_now, assistant_context=turn["assistant_context"],
            ) for turn in transcript)
    if source_turns is not None:
        if len(sources) != 1 or not source_turns:
            raise ValueError("source_turns requires exactly one conversation source")
        for turn in source_turns:
            if not turn.source_text.strip():
                raise ValueError("Turn evidence cannot be blank")
            if turn.assistant_context is not None and not isinstance(turn.assistant_context, str):
                raise ValueError("Assistant context must be a string or None")
            if turn.photo_id is not None and (not isinstance(turn.photo_id, str) or not turn.photo_id.strip()):
                raise ValueError("photo_id must be a non-empty string")
            if turn.observed_at.tzinfo is None or turn.observed_at.utcoffset() is None:
                raise ValueError("Turn timestamps must be timezone-aware")
            if (turn.reminder_id is None) != (turn.reminder_operation is None) or (
                turn.reminder_operation not in {None, "create", "update"}
            ):
                raise ValueError("A reminder turn needs both an ID and a create/update operation")
    candidate_count = 0
    rejected_count = 0
    row_ids: list[int] = []
    relation_counts = {"new": 0, "update": 0, "conflict": 0}
    health_observation_count = 0
    relation_candidate_count = 0
    mode_counts = {
        RETRIEVAL_MODE_BOUNDED: 0,
        RETRIEVAL_MODE_SEMANTIC: 0,
        RETRIEVAL_MODE_FALLBACK: 0,
    }
    embedding_index_failure_count = 0
    health_store = HealthObservationStore(store.db_path)
    with store.transaction() as connection:
        revision = store.memory_revision(connection)
        saving_enabled = store.memory_enabled(connection=connection) and (
            outbox_ids is None or store.outbox_is_current(outbox_ids, connection)
        )
    if refuses_memory("\n".join(turn.source_text for turn in source_turns) if source_turns else "\n".join(sources)):
        saving_enabled = False
    # Expiration is its own short, durable lifecycle transition. In particular,
    # no network request or embedding computation happens while this write lock
    # is held.
    expired_count = store.expire_active(now=resolved_now)

    semantic_ready = retriever is not None
    query_groups = (
        [[turn.source_text for turn in source_turns if not is_memory_irrelevant_request(turn.source_text)]]
        if source_turns is not None else [relation_query_texts(source) for source in sources]
    )
    if retriever is not None and any(query_groups):
        try:
            retriever.backfill_store(store, now=resolved_now)
        except Exception as exc:
            semantic_ready = False
            logger.warning(
                "Memory semantic backfill failed (%s: %s); falling back to "
                "the bounded %d-row recency window for this extraction.",
                type(exc).__name__,
                exc,
                matching_limit,
            )

    planned: list[tuple[dict[str, Any], int, str, MemorySourceTurn | None]] = []
    staged: dict[int, dict[str, Any]] = {}
    inactive_ids: set[int] = set()
    next_provisional_id = -1

    # Extraction can involve a remote 120B model. Keep it entirely outside a
    # live SQLite transaction, while maintaining a provisional batch view so a
    # later source may still update a memory accepted earlier in this batch.
    for source_text, source_queries in zip(sources, query_groups, strict=True):
        # A later refusal in this batch also withholds preceding pending words.
        # Never interpret an assistant's wording as consent or refusal.
        user_evidence = source_text if source_turns is None else "\n".join(turn.source_text for turn in source_turns)
        if not saving_enabled or refuses_memory(user_evidence):
            continue
        with store.transaction() as connection:
            context = _related_memories(
                source_text,
                store=store,
                retriever=retriever if semantic_ready else None,
                connection=connection,
                matching_limit=matching_limit,
                now=resolved_now,
                queries=source_queries,
            )
        if retriever is not None and not semantic_ready:
            context = _RelationContext(
                context.memories, RETRIEVAL_MODE_FALLBACK,
                input_excluded=context.input_excluded,
            )
        visible_memories = [] if context.input_excluded else _merge_staged_memories(
            context.memories,
            staged,
            inactive_ids,
        )
        mode_counts[context.mode] += 1
        relation_candidate_count += len(visible_memories)
        turn_kwargs = (
            {"source_turn_count": len(source_turns)}
            if source_turns is not None and len(source_turns) > 1 else {}
        )
        # Every target in this response was validated against this snapshot,
        # before any of its candidates existed. Keep aliases local to this one
        # response; unknown/stale external IDs never become accepted targets.
        response_targets = {int(memory["id"]): memory for memory in visible_memories}
        response_successors: dict[int, int] = {}
        # "明天要回診" means the day after it was said. A batch recovered after a
        # restart or retry can be extracted a day later, so the model's "today"
        # is the latest turn's local date, not the extraction time.
        said_at = resolved_now if source_turns is None else max(turn.observed_at for turn in source_turns).astimezone(resolved_now.tzinfo)
        extraction_text = source_text
        if source_turns is not None and (transcript := parse_conversation(source_text)):
            # A recovered batch can span local dates. Relative event dates
            # must be based on each original turn, never the last turn's day.
            for item, turn in zip(transcript, source_turns, strict=True):
                item["observed_at"] = turn.observed_at.isoformat()
            extraction_text = json.dumps({"format": "memory_turns_v1", "turns": transcript}, ensure_ascii=False)
        candidates = extractor(
            extraction_text,
            existing_memories=visible_memories,
            now=said_at,
            **turn_kwargs,
        )
        candidate_count += len(candidates)
        if source_turns is not None:
            for candidate in candidates:
                turn_index = candidate.get(
                    "source_turn_index", 1 if len(source_turns) == 1 else None,
                )
                if type(turn_index) is not int or not 1 <= turn_index <= len(source_turns):
                    raise MemoryExtractionError("Candidate has no valid source_turn_index")
            # Model array order is not evidence chronology. Sorting is stable
            # so candidates within a single turn retain the model's order.
            candidates = sorted(candidates, key=lambda item: item.get("source_turn_index", 1))
        for candidate in candidates:
            source_turn = None
            if source_turns is not None:
                turn_index = candidate.get(
                    "source_turn_index", 1 if len(source_turns) == 1 else None,
                )
                if type(turn_index) is not int or not 1 <= turn_index <= len(source_turns):
                    # Never guess which utterance described a health state.
                    raise MemoryExtractionError("Candidate has no valid source_turn_index")
                source_turn = source_turns[turn_index - 1]
            evidence_user = source_text if source_turn is None else source_turn.source_text
            if is_memory_irrelevant_request(evidence_user):
                rejected_count += 1
                continue
            response_kind = confirmation_response(evidence_user)
            if (source_turn is not None and source_turn.assistant_context
                    and candidate.get("type") == "life_story" and response_kind == "ambiguous"):
                rejected_count += 1
                continue
            candidate = ground_candidate(candidate, evidence_user)
            candidate = _photo_story(candidate, source_turn, evidence_user)
            decision = calculate_memory_score(candidate, source_text=evidence_user)
            if not decision.should_store:
                rejected_count += 1
                continue
            with store.transaction() as connection:
                if store.is_suppressed(candidate["content"], evidence_user, connection):
                    rejected_count += 1
                    continue
            candidate = dict(candidate)
            # These fields are assigned by the application, never by the model.
            candidate["observed_at"] = (resolved_now if source_turn is None else source_turn.observed_at).astimezone(ZoneInfo("UTC")).isoformat()
            candidate["source_kind"] = "user_statement"
            candidate["confirmation_status"] = "unconfirmed" if candidate["confidence"] != "high" else "reported"
            if (source_turn is not None and source_turn.assistant_context
                    and response_kind == "explicit"
                    and candidate["confidence"] == "high"):
                candidate["source_kind"] = "user_confirmation"
                candidate["confirmation_status"] = "user_confirmed"
            if candidate.get("relation", "new") == "new":
                duplicate = next((row for row in visible_memories
                    if row["type"] == candidate["type"] and row["content"].strip() == candidate["content"].strip()
                    and row.get("sensitive") == candidate["sensitive"]
                    and row.get("event_time") == candidate.get("event_time")), None)
                if duplicate is not None:
                    candidate.update(relation="update", target_memory_id=duplicate["id"])
                    response_targets[int(duplicate["id"])] = duplicate
            relation = candidate.get("relation", "new")
            original_target = candidate.get("target_memory_id")
            if relation in {"update", "conflict"}:
                if type(original_target) is not int or original_target not in response_targets:
                    raise ValueError(f"{relation} target_memory_id does not reference the response snapshot")
                if response_targets[original_target]["type"] != candidate["type"]:
                    raise ValueError(f"{relation} target_memory_id must have the same memory type")
                # Some model responses call an explicit reversal an update.
                # Keep the old preference as historical rather than overwriting it.
                if relation == "update" and candidate["type"] == "preference" and preference_reversal(
                    response_targets[original_target]["content"], candidate["content"], evidence_user,
                ):
                    relation = candidate["relation"] = "conflict"
                candidate["target_memory_id"] = response_successors.get(original_target, original_target)
                # For unmodified external targets, require the exact version
                # the analyzer saw. Later in-batch successors are checked by
                # the normal active/type guards instead.
                if original_target > 0 and original_target not in staged and original_target not in response_successors:
                    candidate["_expected_updated_at"] = response_targets[original_target].get("updated_at")
            replacement_id = next_provisional_id
            # Preserve the surrounding confirmation question for audit, but
            # keep its assistant role structural. Health evidence below still
            # uses only the original user's words.
            evidence_text = source_text if source_turn is None else (
                source_turn.source_text if source_turn.assistant_context is None else
                format_conversation(((source_turn.source_text, source_turn.assistant_context),))
            )
            planned.append((candidate, decision.total_score, evidence_text, source_turn))
            next_provisional_id = _stage_candidate(
                candidate,
                decision.total_score,
                source_text,
                staged=staged,
                visible_memories=visible_memories,
                inactive_ids=inactive_ids,
                next_provisional_id=next_provisional_id,
            )
            if relation == "conflict":
                response_successors[original_target] = replacement_id
            visible_memories = _merge_staged_memories(
                context.memories,
                staged,
                inactive_ids,
            )

    provisional_to_real: dict[int, int] = {}
    index_contents: dict[int, str] = {}
    # Event rows written from each reminder turn, keyed by the turn object.
    reminder_events: dict[int, list[int]] = {}
    # Only deterministic local SQLite work remains here. If any relation became
    # invalid concurrently, the whole planned batch and its health observations
    # roll back together.
    with store.transaction() as connection:
        # Claim before writes so another recovered runtime cannot commit the
        # same evidence twice. Pause/manual changes can invalidate an in-flight
        # batch without cancelling its SDK/SQLite worker.
        connection.execute("BEGIN IMMEDIATE")
        if (not store.memory_enabled(connection=connection)
                or store.memory_revision(connection) != revision
                or (outbox_ids is not None and not store.outbox_is_current(outbox_ids, connection))):
            rejected_count += len(planned)
            planned = []
            source_turns = ()
        for original_candidate, total_score, source_text, source_turn in planned:
            candidate = dict(original_candidate)
            target_id = candidate.get("target_memory_id")
            if type(target_id) is int and target_id < 0:
                candidate["target_memory_id"] = provisional_to_real[target_id]

            provisional_id: int | None = None
            if candidate.get("relation", "new") in {"new", "conflict"}:
                # Staging assigned negative IDs in acceptance order. Find the
                # next one that has not yet been mapped.
                provisional_id = -1
                while provisional_id in provisional_to_real:
                    provisional_id -= 1

            applied = store.apply_candidate(
                candidate,
                total_score,
                source_text,
                connection=connection,
                now=resolved_now,
                named_day_until=_named_day_until(
                    candidate,
                    source_text if source_turn is None else source_turn.source_text,
                    resolved_now if source_turn is None else source_turn.observed_at,
                ),
            )
            if provisional_id is not None:
                provisional_to_real[provisional_id] = applied.row_id
            row_ids.append(applied.row_id)
            relation_counts[applied.relation] += 1
            observation_id = health_store.append_candidate(
                candidate,
                source_text if source_turn is None else source_turn.source_text,
                applied.row_id,
                now=resolved_now if source_turn is None else source_turn.observed_at,
                connection=connection,
            )
            if observation_id is not None:
                health_observation_count += 1
            index_contents[applied.row_id] = candidate["content"]
            if source_turn is not None and source_turn.photo_id is not None and (
                    candidate["type"] == "life_story" or mentions_photo(candidate["content"])):
                # A life story, or anything said relative to the photo, belongs with it (2026-11-17).
                connection.execute(
                    "INSERT OR IGNORE INTO memory_photo_links(memory_id, photo_id, created_at) VALUES (?, ?, ?)",
                    (applied.row_id, source_turn.photo_id, resolved_now.isoformat()),
                )
            if source_turn is not None and source_turn.reminder_id is not None and candidate["type"] == "event":
                reminder_events.setdefault(id(source_turn), []).append(applied.row_id)

        # In spoken order, so a creation is linked before a later update in the
        # same batch supersedes it. An update with no new event still retires
        # the stale time: the reminder table already holds the new one.
        for turn in source_turns or ():
            if turn.reminder_id is not None:
                store.link_reminder_turn(
                    turn.reminder_id,
                    turn.reminder_operation,
                    reminder_events.get(id(turn), ()),
                    connection=connection,
                    now=resolved_now,
                )
        if outbox_ids is not None:
            store.acknowledge_turns(outbox_ids, connection)
        # Immediate expiry must take effect before context refresh, without
        # discarding historical rows or the health observations written above.
        expired_count += store.expire_active(now=resolved_now, connection=connection)
        index_contents = {memory_id: content for memory_id, content in index_contents.items()
                          if connection.execute("SELECT 1 FROM memories WHERE id = ? AND status != 'expired'",
                                                (memory_id,)).fetchone()}

    if retriever is not None:
        for memory_id, content in index_contents.items():
            if not _index_applied_memory(
                retriever,
                store,
                memory_id,
                content,
                now=resolved_now,
            ):
                embedding_index_failure_count += 1

    return MemoryExtractionSummary(
        source_count=len(sources),
        candidate_count=candidate_count,
        stored_count=len(row_ids),
        rejected_count=rejected_count,
        stored_row_ids=tuple(row_ids),
        new_count=relation_counts["new"],
        update_count=relation_counts["update"],
        conflict_count=relation_counts["conflict"],
        expired_count=expired_count,
        health_observation_count=health_observation_count,
        relation_candidate_count=relation_candidate_count,
        semantic_retrieval_count=mode_counts[RETRIEVAL_MODE_SEMANTIC],
        semantic_fallback_count=mode_counts[RETRIEVAL_MODE_FALLBACK],
        embedding_index_failure_count=embedding_index_failure_count,
    )


def _index_applied_memory(
    retriever: MemorySemanticRetriever,
    store: MemoryStore,
    memory_id: int,
    content: str,
    *,
    now: datetime,
) -> bool:
    """Embed a just-written row without ever rolling back the memory itself.

    A missing vector is self-healing: `backfill()` re-detects the row as stale
    on the next extraction, so failing here costs recall once, not correctness.
    """
    try:
        retriever.index_memory_store(store, memory_id, content, now=now)
    except Exception as exc:
        logger.warning(
            "Could not index memory #%d for semantic retrieval (%s: %s); "
            "it will be backfilled on the next extraction.",
            memory_id,
            type(exc).__name__,
            exc,
        )
        return False
    return True
