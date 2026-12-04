"""Knowledge base with a write-back loop and one hard rule: drafts are never retrievable.

Documents carry a status (draft / approved / rejected) and a plant tag ("*" = all plants).
search() only returns approved documents for plants the caller can read. Agent-written
incident reports start as drafts and become searchable only after a person approves them.

Retrieval is a simple keyword score to keep the demo dependency-free. In production this
sits on the company RAG platform (hybrid search + reranking); the status and plant filters
are the part that matters here, and they move over unchanged as metadata filters.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

from .store import Store, now

WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
STOP = {"the", "a", "an", "of", "on", "in", "to", "and", "or", "is", "are", "for", "what", "how", "do", "i", "we", "it", "this", "that", "with"}


def tokens(text: str) -> set[str]:
    return {w for w in WORD.findall(text.lower()) if w not in STOP}


class Knowledge:
    def __init__(self, store: Store):
        self.db = store.conn

    def load_seed(self, folder: str | Path) -> int:
        """Load approved reference documents (OCAP, glossary, past cases) from markdown files."""
        count = 0
        for path in sorted(Path(folder).glob("*.md")):
            meta, body = _parse(path.read_text(encoding="utf-8"))
            self.db.execute(
                "INSERT OR REPLACE INTO docs (id, kind, plant, title, body, status, author, approver, approved_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (path.stem, meta.get("kind", "doc"), meta.get("plant", "*"), meta.get("title", path.stem), body,
                 "approved", meta.get("author", "seed"), meta.get("approver", "seed"), meta.get("approved_at", now())),
            )
            count += 1
        self.db.commit()
        return count

    def search(self, query: str, plants: tuple[str, ...] | list[str], limit: int = 3) -> list[dict]:
        q = tokens(query)
        marks = ",".join("?" * len(plants))
        rows = self.db.execute(
            f"SELECT * FROM docs WHERE status = 'approved' AND (plant = '*' OR plant IN ({marks}))", tuple(plants)
        ).fetchall()
        scored = []
        for r in rows:
            title, body = tokens(r["title"]), tokens(r["body"])
            score = 2 * len(q & title) + len(q & body)
            if score:
                scored.append((score, r))
        scored.sort(key=lambda x: (-x[0], x[1]["id"]))
        return [
            {"id": r["id"], "kind": r["kind"], "plant": r["plant"], "title": r["title"], "body": r["body"],
             "approver": r["approver"]}
            for _, r in scored[:limit]
        ]

    def add_draft(self, incident_id: str, plant: str, title: str, body: str) -> str:
        doc_id = "case-" + incident_id.lower()
        self.db.execute(
            "INSERT OR REPLACE INTO docs (id, kind, plant, title, body, status, author, incident_id, draft_body) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (doc_id, "case", plant, title, body, "draft", "agent", incident_id, body),
        )
        self.db.commit()
        return doc_id

    def approve(self, doc_id: str, reviewer: str, final_body: str | None = None) -> None:
        sets = "status = 'approved', approver = ?, approved_at = ?"
        args: list = [reviewer, now()]
        if final_body:
            sets += ", body = ?"
            args.append(final_body)
        self.db.execute(f"UPDATE docs SET {sets} WHERE id = ?", (*args, doc_id))
        self.db.commit()

    def reject(self, doc_id: str, reviewer: str) -> None:
        self.db.execute("UPDATE docs SET status = 'rejected', approver = ? WHERE id = ?", (reviewer, doc_id))
        self.db.commit()

    def get(self, doc_id: str) -> dict | None:
        r = self.db.execute("SELECT * FROM docs WHERE id = ?", (doc_id,)).fetchone()
        return dict(r) if r else None


def _parse(text: str) -> tuple[dict, str]:
    """Front matter is a block of `key: value` lines between two `---` lines."""
    meta: dict[str, str] = {}
    if text.startswith("---\n"):
        head, _, body = text[4:].partition("\n---\n")
        for line in head.splitlines():
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
        return meta, body.strip()
    return meta, text.strip()
