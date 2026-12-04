"""Remove OCR text and coordinates from stored prescriptions, review drafts and recognition history.

prescription_source_rows kept every OCR line (text + polygon) of a saved prescription for good, and its reviewed
rows kept the OCR candidate sources with the same text and polygons. They now keep a content-free audit (counts,
classification reason, source line indices) and field candidates without text or coordinates; the reviewer's
confirmed values and the pickup data are untouched. Live review drafts are rewritten the same way. Raw OCR lines
in recognition history were masked by an older, weaker rule set and are cleared (they expired within 30 days).

The transformation is self-contained on purpose: it must not change when application code does.

Revision ID: 20261204_0035
Revises: 20261204_0034
"""
from __future__ import annotations

import json

from alembic import op
import sqlalchemy as sa

revision = "20261204_0035"
down_revision = "20261204_0034"
branch_labels = None
depends_on = None


def _refs(sources):
    return [{"view": source.get("view"), "index": source.get("source_line_index", source.get("index")),
             **({"confidence": source["confidence"]} if "confidence" in source else {})}
            for source in sources or [] if isinstance(source, dict)]


def _field(field):
    if not isinstance(field, dict):
        return field
    result = {key: field[key] for key in ("status", "candidate_value") if key in field}
    if "candidates" in field:
        result["candidates"] = [
            {**{key: option[key] for key in ("value", "ocr_value", "confidence") if key in option},
             "sources": _refs(option.get("sources"))}
            for option in field.get("candidates") or [] if isinstance(option, dict)]
    return result


def _row(row):
    if not isinstance(row, dict):
        return row
    return {**row, "fields": {key: _field(value) for key, value in (row.get("fields") or {}).items()}}


def _audit(evidence):
    evidence = evidence if isinstance(evidence, dict) else {}
    classification = evidence.get("classification") or {}
    return {"format": "ocr-audit-v1", "classification_reason": classification.get("reason"),
            "classification_sources": _refs(classification.get("sources")),
            "ocr_line_count": len(evidence.get("ocr_lines") or []),
            "corroborating_line_count": len(evidence.get("corroborating_ocr_lines") or []),
            "unassigned_line_count": len(evidence.get("unassigned_source_line_indices") or []),
            "redaction": {"migrated": True}}


def _source(candidates):
    if candidates.get("format") == "ocr-audit-v1":
        return candidates
    if candidates.get("format") == "ocr-evidence-v1":
        return _audit(candidates.get("evidence"))
    if candidates.get("format") == "reviewed-v1":
        return {**candidates, "ocr": _row(candidates.get("ocr"))}
    return {key: _field(value) for key, value in candidates.items()}


def _draft(structure):
    result = {**structure, "rows": [_row(row) for row in structure.get("rows") or []]}
    if structure.get("prescription"):
        result["prescription"] = {key: _field(value) for key, value in structure["prescription"].items()}
    if "ocr_evidence" in result:
        result["ocr_audit"] = _audit(result.pop("ocr_evidence"))
    return result


def _rewrite(bind, table, key, column, transform):
    rows = bind.execute(sa.text(
        f"SELECT {key}, {column}::text FROM {table} WHERE {column}::text LIKE '%\"raw_text\"%' "
        f"OR {column}::text LIKE '%\"polygon\"%' OR {column}::text LIKE '%\"ocr_evidence\"%'")).all()
    for identifier, payload in rows:
        bind.execute(sa.text(f"UPDATE {table} SET {column} = CAST(:value AS jsonb) WHERE {key} = :id"),
                     {"id": identifier, "value": json.dumps(transform(json.loads(payload)), ensure_ascii=False)})
    return len(rows)


def upgrade() -> None:
    bind = op.get_bind()
    _rewrite(bind, "prescription_source_rows", "id", "candidates", _source)
    _rewrite(bind, "medication_review_drafts", "id", "structure", _draft)
    op.execute("UPDATE medication_ocr_history SET raw_ocr = NULL, raw_ocr_expires_at = NULL WHERE raw_ocr IS NOT NULL")


def downgrade() -> None:
    # The removed OCR text cannot be restored. Earlier code would list an audit row as a medication row.
    op.execute("DELETE FROM prescription_source_rows WHERE candidates->>'format' = 'ocr-audit-v1'")
