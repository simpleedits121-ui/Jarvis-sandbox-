"""Persistent shared memory for JARVIS projects, tasks, agents and knowledge.

Backed by SQLite so records survive worker/app restarts. Retrieval is keyword + recency based and
bounded; callers assemble a compressed context window instead of loading all history.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

SCOPES = ("project", "task", "agent", "conversation", "knowledge")
_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "is", "are", "be",
    "this", "that", "it", "as", "at", "by", "from", "into", "make", "create", "build", "please",
    "can", "you", "me", "my", "we", "our", "i", "jarvis",
}


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9_]+", (text or "").lower()) if len(t) > 1 and t not in _STOPWORDS}


class MemoryStore:
    def __init__(self, workspace: Path):
        self.root = Path(workspace).resolve() / "memory"
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "jarvis_memory.sqlite3"
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'note',
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    importance REAL NOT NULL DEFAULT 0.5,
                    source_task_id TEXT,
                    metadata TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(scope, scope_id, updated_at)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_task ON memories(source_task_id)")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ writes
    def remember(
        self,
        scope: str,
        scope_id: str,
        content: str,
        *,
        kind: str = "note",
        tags: Iterable[str] = (),
        importance: float = 0.5,
        source_task_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if scope not in SCOPES:
            raise ValueError(f"Unknown memory scope: {scope}")
        content = (content or "").strip()
        if not content:
            raise ValueError("Memory content cannot be empty")
        if len(content) > 8000:
            content = content[:8000]
        scope_id = str(scope_id or "default")[:120]
        clean_tags = sorted({str(t).strip().lower()[:40] for t in tags if str(t).strip()})[:20]
        now = int(time.time())
        entry_id = "mem-" + uuid.uuid4().hex[:16]
        with self._lock:
            self._conn.execute(
                "INSERT INTO memories(id, scope, scope_id, kind, content, tags, importance, source_task_id, metadata, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (entry_id, scope, scope_id, str(kind)[:40], content, ",".join(clean_tags),
                 max(0.0, min(1.0, float(importance))), source_task_id, json.dumps(metadata or {}, ensure_ascii=False)[:4000], now, now),
            )
            self._conn.commit()
        return self.get(entry_id) or {}

    def update(self, entry_id: str, *, content: str | None = None, importance: float | None = None, tags: Iterable[str] | None = None) -> dict[str, Any] | None:
        row = self.get(entry_id)
        if not row:
            return None
        new_content = content.strip()[:8000] if content and content.strip() else row["content"]
        new_importance = row["importance"] if importance is None else max(0.0, min(1.0, float(importance)))
        new_tags = ",".join(sorted({str(t).strip().lower() for t in tags if str(t).strip()})) if tags is not None else ",".join(row["tags"])
        with self._lock:
            self._conn.execute("UPDATE memories SET content=?, importance=?, tags=?, updated_at=? WHERE id=?",
                               (new_content, new_importance, new_tags, int(time.time()), entry_id))
            self._conn.commit()
        return self.get(entry_id)

    def forget(self, entry_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories WHERE id=?", (entry_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def clear_scope(self, scope: str, scope_id: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories WHERE scope=? AND scope_id=?", (scope, scope_id))
            self._conn.commit()
            return cur.rowcount

    # ------------------------------------------------------------------ reads
    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        tags = [t for t in str(row["tags"] or "").split(",") if t]
        try:
            metadata = json.loads(row["metadata"] or "{}")
        except ValueError:
            metadata = {}
        return {
            "id": row["id"], "scope": row["scope"], "scope_id": row["scope_id"], "kind": row["kind"],
            "content": row["content"], "tags": tags, "importance": row["importance"],
            "source_task_id": row["source_task_id"], "metadata": metadata,
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def get(self, entry_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM memories WHERE id=?", (entry_id,)).fetchone()
        return self._row(row) if row else None

    def recent(self, scope: str | None = None, scope_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        sql = "SELECT * FROM memories"
        clauses: list[str] = []
        params: list[Any] = []
        if scope:
            clauses.append("scope=?")
            params.append(scope)
        if scope_id:
            clauses.append("scope_id=?")
            params.append(scope_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC, created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row(r) for r in rows]

    def search(
        self,
        query: str,
        *,
        scopes: Iterable[str] | None = None,
        scope_id: str | None = None,
        limit: int = 8,
        since: int | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 50))
        q_tokens = _tokens(query)
        sql = "SELECT * FROM memories"
        clauses: list[str] = []
        params: list[Any] = []
        scope_list = [s for s in (scopes or []) if s in SCOPES]
        if scope_list:
            clauses.append("scope IN (" + ",".join("?" for _ in scope_list) + ")")
            params.extend(scope_list)
        if scope_id:
            clauses.append("scope_id=?")
            params.append(scope_id)
        if since:
            clauses.append("updated_at>=?")
            params.append(int(since))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        # Bound the candidate window; the compressed context is never built from unbounded history.
        sql += " ORDER BY updated_at DESC LIMIT 2000"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        now = int(time.time())
        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            entry = self._row(row)
            if q_tokens:
                haystack = _tokens(entry["content"] + " " + entry["kind"] + " " + " ".join(entry["tags"]))
                overlap = len(q_tokens & haystack)
                if overlap == 0:
                    continue
                score = overlap / len(q_tokens) + 0.35 * (len(q_tokens & _tokens(" ".join(entry["tags"]))) / len(q_tokens))
            else:
                score = 0.0
            age_days = max(0.0, (now - entry["updated_at"]) / 86400.0)
            score += 0.25 * entry["importance"] + 0.15 / (1.0 + age_days / 7.0)
            if entry["kind"] in ("plan", "result", "summary", "decision"):
                score += 0.05
            scored.append((score, entry))
        scored.sort(key=lambda pair: (pair[0], pair[1]["updated_at"]), reverse=True)
        return [dict(entry, score=round(score, 4)) for score, entry in scored[:limit]]

    def build_context(
        self,
        goal: str,
        *,
        project_id: str = "default",
        task_id: str | None = None,
        agent_id: str | None = None,
        limit: int = 6,
        budget_chars: int = 3500,
    ) -> dict[str, Any]:
        """Assemble a small, relevant, compressed context block for a model prompt."""
        budget_chars = max(500, min(int(budget_chars), 12000))
        picked: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(rows: list[dict[str, Any]]) -> None:
            for row in rows:
                if row["id"] in seen:
                    continue
                seen.add(row["id"])
                picked.append(row)

        # 1) Task-scoped recent records for the current task (most relevant history first).
        if task_id:
            add(self.search(goal, scopes=("task",), scope_id=task_id, limit=max(2, limit // 2)))
            add(self.recent("task", task_id, limit=2))
        # 2) Project knowledge relevant to the current goal.
        add(self.search(goal, scopes=("project", "knowledge"), scope_id=None, limit=limit))
        # Project records scoped to the project id as well as global project scope.
        add(self.search(goal, scopes=("project",), scope_id=project_id, limit=max(2, limit // 2)))
        # 3) The acting agent's own memory.
        if agent_id:
            add(self.search(goal, scopes=("agent",), scope_id=agent_id, limit=max(2, limit // 3)))

        # Only keep project/knowledge memories whose scope matches the current project unless the
        # caller deliberately stored them under "default"/global.
        filtered: list[dict[str, Any]] = []
        for row in picked:
            if row["scope"] == "project" and row["scope_id"] not in (project_id, "default", "global"):
                continue
            filtered.append(row)
        kept: list[dict[str, Any]] = []
        used = 0
        for row in filtered[:limit]:
            line = f"[{row['scope']}/{row['kind']}] {row['content']}"
            if len(line) > 900:
                line = line[:897] + "..."
            if used + len(line) + 1 > budget_chars and kept:
                break
            kept.append({"id": row["id"], "scope": row["scope"], "scope_id": row["scope_id"], "kind": row["kind"],
                         "content": row["content"][:900], "score": row.get("score", 0.0), "updated_at": row["updated_at"]})
            used += len(line) + 1
        summary = "\n".join(f"- ({r['scope']}/{r['kind']}) {r['content'][:300]}" for r in kept)
        return {
            "items": kept,
            "count": len(kept),
            "truncated_from": max(0, len(filtered) - len(kept)),
            "estimated_chars": used,
            "budget_chars": budget_chars,
            "compressed_summary": summary,
            "scopes_considered": ["project", "knowledge", "agent", "task"],
        }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            by_scope = {row[0]: row[1] for row in self._conn.execute("SELECT scope, COUNT(*) FROM memories GROUP BY scope")}
            by_kind = {row[0]: row[1] for row in self._conn.execute("SELECT kind, COUNT(*) FROM memories GROUP BY kind")}
        return {"total": total, "by_scope": by_scope, "by_kind": by_kind, "db_path": str(self.db_path)}
