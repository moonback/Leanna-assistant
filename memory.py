"""Mémoire persistante de Leanna (SQLite)."""
import os
import sqlite3
from pathlib import Path

DB_PATH = Path(os.environ.get("LEANNA_DB", "data/leanna.db"))


def _connect() -> sqlite3.Connection:
    # une connexion par appel : les outils tournent dans des threads différents
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, text TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP)")
    db.execute("CREATE TABLE IF NOT EXISTS missions (num INTEGER PRIMARY KEY, goal TEXT NOT NULL, agent TEXT, "
               "status TEXT NOT NULL, result TEXT, updated TEXT DEFAULT CURRENT_TIMESTAMP)")
    return db


def save_mission(num: int, goal: str, agent: str, status: str, result: str | None) -> None:
    with _connect() as db:
        db.execute("INSERT OR REPLACE INTO missions (num, goal, agent, status, result) VALUES (?, ?, ?, ?, ?)",
                   (num, goal, agent, status, result))


def load_missions(limit: int = 20) -> list[dict]:
    """Les dernières missions, de la plus ancienne à la plus récente."""
    with _connect() as db:
        rows = db.execute("SELECT num, goal, agent, status, result FROM missions ORDER BY num DESC LIMIT ?",
                          (limit,)).fetchall()
    return [dict(zip(("num", "goal", "agent", "status", "result"), r)) for r in reversed(rows)]


def interrupt_running_missions() -> None:
    """Au démarrage : une mission « en cours » appartient à un processus mort."""
    with _connect() as db:
        db.execute("UPDATE missions SET status = 'interrompue' WHERE status = 'en cours'")


def remember(text: str) -> str:
    with _connect() as db:
        db.execute("INSERT INTO facts (text) VALUES (?)", (text,))
    return "mémorisé"


def recall(query: str = "", limit: int = 10) -> list[str]:
    """Faits contenant tous les mots de la requête, du plus récent au plus ancien."""
    # shortcut: recherche par mots-clés LIKE, passer aux embeddings si la mémoire dépasse quelques centaines de faits
    words = query.split()
    sql = "SELECT text FROM facts" + (" WHERE " + " AND ".join("text LIKE ?" for _ in words) if words else "")
    with _connect() as db:
        rows = db.execute(sql + " ORDER BY id DESC LIMIT ?", [f"%{w}%" for w in words] + [limit]).fetchall()
    return [r[0] for r in rows]
