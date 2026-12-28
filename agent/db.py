"""Estado persistente em SQLite: semanas, temas, posts e o que o bot espera do humano."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from .config import cfg

SCHEMA = """
CREATE TABLE IF NOT EXISTS weeks (
  id INTEGER PRIMARY KEY,
  week_start TEXT UNIQUE NOT NULL,      -- data da segunda-feira, ISO
  n_posts INTEGER,                      -- definido pelo humano
  direction TEXT,                       -- direcionamento acumulado da semana
  status TEXT NOT NULL DEFAULT 'asking' -- asking | researching | proposing | done
);
CREATE TABLE IF NOT EXISTS topics (
  id INTEGER PRIMARY KEY,
  week_id INTEGER,                      -- NULL quando é pedido avulso
  origin TEXT NOT NULL DEFAULT 'weekly',-- weekly | request
  batch TEXT,                           -- linhagem de propostas (rodada de pesquisa + substitutas)
  brief TEXT,                           -- pedido/direcionamento que gerou a rodada
  status TEXT NOT NULL,                 -- backlog | proposed | rejected | approved | deleted
  title TEXT NOT NULL,
  payload TEXT NOT NULL,                -- JSON completo da proposta
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY,
  topic_id INTEGER NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL,                 -- review | changes | superseded | approved | published | failed | deleted
  content TEXT NOT NULL,                -- JSON: slides + legendas
  render_dir TEXT,
  feedback TEXT,
  photos TEXT,                          -- JSON: fotos usadas
  metricool TEXT,                       -- JSON: ids/retornos da Metricool
  created_at TEXT NOT NULL,
  published_at TEXT
);
CREATE TABLE IF NOT EXISTS chat_state (
  chat_id INTEGER PRIMARY KEY,
  awaiting TEXT,                        -- theme | direction | request | revision | schedule | caption |
                                        -- cover | tweet_dir | tweet_when | tweet_request | NULL
  ref_id INTEGER
);
CREATE TABLE IF NOT EXISTS costs (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                   -- research (ref = batch) | post (ref = post id) | tweet (ref = tweet id) |
                                        -- draft (ref = topic id: criação que parou antes do post)
  ref TEXT NOT NULL,
  usd REAL NOT NULL,
  detail TEXT,                          -- JSON: chamadas, tokens, buscas, imagens, agents (custo por agente)
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tweets (
  id INTEGER PRIMARY KEY,
  week_start TEXT NOT NULL,             -- semana da cota de tweets
  post_id INTEGER,                      -- post do Instagram/LinkedIn que originou (NULL = autônomo)
  status TEXT NOT NULL,                 -- review | approved | published | discarded | failed
  text TEXT NOT NULL,
  payload TEXT,                         -- JSON: ângulo, fonte, briefing, revisor
  buffer TEXT,                          -- JSON: publicação no Buffer
  created_at TEXT NOT NULL,
  published_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,                 -- ex.: x_mode, x_tweets_per_week (mudados pelo /x)
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metrics (
  post_id INTEGER PRIMARY KEY,
  data TEXT NOT NULL,                   -- JSON: {rede: {métrica: valor}} (agent/metrics.py)
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drafts (
  topic_id INTEGER PRIMARY KEY,         -- criação começada e ainda sem post pronto (ou parada pelo humano)
  chat_id INTEGER,
  media TEXT,                           -- free | runway | higgsfield
  content TEXT,                         -- JSON: texto já escrito, para retomar sem escrever (e pagar) de novo
  expires_at TEXT                       -- rascunho com prazo: depois disso, sai do banco (NULL = sem prazo)
);
CREATE TABLE IF NOT EXISTS chat_alias (
  old_id INTEGER PRIMARY KEY,           -- grupo comum autorizado no .env
  new_id INTEGER NOT NULL               -- supergrupo em que ele foi convertido pelo Telegram
);
"""


@contextmanager
def conn() -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(cfg.db_path)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def row(sql: str, *args: Any) -> dict | None:
    with conn() as c:
        r = c.execute(sql, args).fetchone()
        return dict(r) if r else None


def rows(sql: str, *args: Any) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def execute(sql: str, *args: Any) -> int:
    with conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


# ---------- semanas ----------

def get_or_create_week(week_start: str) -> dict:
    w = row("SELECT * FROM weeks WHERE week_start = ?", week_start)
    if w:
        return w
    execute("INSERT INTO weeks (week_start) VALUES (?)", week_start)
    return row("SELECT * FROM weeks WHERE week_start = ?", week_start)


def update_week(week_id: int, **fields: Any) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    execute(f"UPDATE weeks SET {sets} WHERE id = ?", *fields.values(), week_id)


# ---------- temas ----------

def add_topic(week_id: int | None, payload: dict, status: str, origin: str = "weekly",
              batch: str | None = None, brief: str | None = None) -> int:
    return execute(
        "INSERT INTO topics (week_id, origin, batch, brief, status, title, payload, created_at) VALUES (?,?,?,?,?,?,?,?)",
        week_id, origin, batch, brief, status, payload["title"], json.dumps(payload, ensure_ascii=False), now(),
    )


def next_backlog(batch: str) -> dict | None:
    r = row("SELECT id FROM topics WHERE batch = ? AND status = 'backlog' ORDER BY id LIMIT 1", batch)
    return topic(r["id"]) if r else None


def topic(topic_id: int) -> dict:
    t = row("SELECT * FROM topics WHERE id = ?", topic_id)
    t["payload"] = json.loads(t["payload"])
    return t


def set_topic_status(topic_id: int, status: str) -> None:
    execute("UPDATE topics SET status = ? WHERE id = ?", status, topic_id)


def week_topics(week_id: int, status: str | None = None) -> list[dict]:
    if status:
        rs = rows("SELECT * FROM topics WHERE week_id = ? AND status = ? ORDER BY id", week_id, status)
    else:
        rs = rows("SELECT * FROM topics WHERE week_id = ? ORDER BY id", week_id)
    for r in rs:
        r["payload"] = json.loads(r["payload"])
    return rs


def recent_titles(limit: int = 40) -> list[str]:
    """Temas já aprovados ou propostos recentemente, para evitar repetição."""
    rs = rows("SELECT title, status FROM topics WHERE status != 'deleted' ORDER BY id DESC LIMIT ?", limit)
    return [f"{r['title']} ({r['status']})" for r in rs]


# ---------- posts ----------

def add_post(topic_id: int, content: dict, render_dir: str, photos: list[str], version: int = 1) -> int:
    return execute(
        "INSERT INTO posts (topic_id, version, status, content, render_dir, photos, created_at) VALUES (?,?,?,?,?,?,?)",
        topic_id, version, "review", json.dumps(content, ensure_ascii=False), render_dir, json.dumps(photos), now(),
    )


def post(post_id: int) -> dict:
    p = row("SELECT * FROM posts WHERE id = ?", post_id)
    p["content"] = json.loads(p["content"])
    p["photos"] = json.loads(p["photos"] or "[]")
    p["metricool"] = json.loads(p["metricool"]) if p.get("metricool") else {}  # registro da publicação
    return p


def update_post(post_id: int, **fields: Any) -> None:
    for k, v in fields.items():
        if isinstance(v, (dict, list)):
            fields[k] = json.dumps(v, ensure_ascii=False)
    sets = ", ".join(f"{k} = ?" for k in fields)
    execute(f"UPDATE posts SET {sets} WHERE id = ?", *fields.values(), post_id)


# ---------- rascunhos ----------

def save_draft(topic_id: int, **fields: Any) -> None:
    if "content" in fields:
        fields["content"] = json.dumps(fields["content"], ensure_ascii=False)
    cols = ", ".join(fields)
    execute(f"INSERT INTO drafts (topic_id, {cols}) VALUES (?{', ?' * len(fields)}) "
            f"ON CONFLICT(topic_id) DO UPDATE SET {', '.join(f'{k} = excluded.{k}' for k in fields)}",
            topic_id, *fields.values())


def draft(topic_id: int) -> dict:
    d = row("SELECT * FROM drafts WHERE topic_id = ?", topic_id) or {}
    return {**d, "content": json.loads(d["content"])} if d.get("content") else d


def keep_draft(topic_id: int) -> None:
    """O humano retomou o assunto: o prazo de exclusão deixa de valer."""
    execute("UPDATE drafts SET expires_at = NULL WHERE topic_id = ?", topic_id)


def drop_draft(topic_id: int) -> None:
    execute("DELETE FROM drafts WHERE topic_id = ?", topic_id)


def purge_topic(topic_id: int) -> None:
    """Apaga do banco o tema, as versões do post, o rascunho e as reservas do mesmo pedido.
    Fica só o número de cada registro, vazio: o SQLite reaproveitaria o id, e um botão antigo do Telegram
    (ou o custo já gasto) passaria a valer para outro post."""
    with conn() as c:
        c.execute("UPDATE posts SET status = 'deleted', content = '{}', photos = '[]', feedback = NULL, "
                  "render_dir = NULL, metricool = NULL WHERE topic_id = ?", (topic_id,))
        c.execute("UPDATE topics SET status = 'deleted', title = '', payload = '{}', brief = NULL WHERE id = ? OR "
                  "(status = 'backlog' AND origin = 'request' AND batch = (SELECT batch FROM topics WHERE id = ?))",
                  (topic_id, topic_id))
        c.execute("DELETE FROM drafts WHERE topic_id = ?", (topic_id,))


def recent_photos(limit: int = 6) -> list[str]:
    out: list[str] = []
    for r in rows("SELECT photos FROM posts ORDER BY id DESC LIMIT ?", limit):
        out += json.loads(r["photos"] or "[]")
    return out


def save_metrics(post_id: int, data: dict) -> None:
    execute("INSERT OR REPLACE INTO metrics (post_id, data, updated_at) VALUES (?,?,?)",
            post_id, json.dumps(data, ensure_ascii=False), now())


def week_published_count(week_id: int) -> int:
    r = row(
        "SELECT COUNT(*) AS n FROM posts p JOIN topics t ON t.id = p.topic_id "
        "WHERE t.week_id = ? AND p.status IN ('approved','published')", week_id,
    )
    return r["n"] if r else 0


# ---------- conversa ----------

def set_awaiting(chat_id: int, awaiting: str | None, ref_id: int | None = None) -> None:
    execute(
        "INSERT INTO chat_state (chat_id, awaiting, ref_id) VALUES (?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET awaiting = excluded.awaiting, ref_id = excluded.ref_id",
        chat_id, awaiting, ref_id,
    )


def awaiting(chat_id: int) -> tuple[str | None, int | None]:
    r = row("SELECT awaiting, ref_id FROM chat_state WHERE chat_id = ?", chat_id)
    return (r["awaiting"], r["ref_id"]) if r else (None, None)


# ---------- grupo convertido em supergrupo ----------

def add_alias(old_id: int, new_id: int) -> None:
    execute("INSERT OR REPLACE INTO chat_alias (old_id, new_id) VALUES (?, ?)", old_id, new_id)


def resolve_chat(chat_id: int) -> int:
    """ID atual de um chat do .env (segue a conversão de grupo em supergrupo)."""
    r = row("SELECT new_id FROM chat_alias WHERE old_id = ?", chat_id)
    return r["new_id"] if r else chat_id


def aliases_of(chat_ids: list[int]) -> set[int]:
    if not chat_ids:
        return set()
    marks = ",".join("?" * len(chat_ids))
    return {r["new_id"] for r in rows(f"SELECT new_id FROM chat_alias WHERE old_id IN ({marks})", *chat_ids)}


# ---------- custos da OpenAI ----------

def add_cost(kind: str, ref, detail: dict) -> None:
    execute("INSERT INTO costs (kind, ref, usd, detail, created_at) VALUES (?,?,?,?,?)",
            kind, str(ref), detail["usd"], json.dumps(detail), now())


def cost(kind: str, ref) -> float:
    r = row("SELECT COALESCE(SUM(usd), 0) AS v FROM costs WHERE kind = ? AND ref = ?", kind, str(ref))
    return r["v"] if r else 0.0


def topic_posts_cost(topic_id: int) -> float:
    r = row("SELECT COALESCE(SUM(c.usd), 0) AS v FROM costs c JOIN posts p ON c.kind = 'post' AND c.ref = CAST(p.id AS TEXT) "
            "WHERE p.topic_id = ?", topic_id)
    return r["v"] if r else 0.0


def cost_since(iso_date: str) -> float:
    r = row("SELECT COALESCE(SUM(usd), 0) AS v FROM costs WHERE created_at >= ?", iso_date)
    return r["v"] if r else 0.0


def _split(sql: str, *args) -> dict[str, float]:
    """Soma o custo por agente (openai, reviewer, video) das linhas de custo selecionadas.
    Registros antigos, sem a divisão, contam como OpenAI."""
    out: dict[str, float] = {}
    for r in rows(sql, *args):
        det = json.loads(r["detail"] or "{}")
        agents = det.get("agents") or {"openai": r["usd"]}
        for k, v in agents.items():
            out[k] = out.get(k, 0.0) + v
    return out


def cost_split(kind: str, ref) -> dict[str, float]:
    return _split("SELECT usd, detail FROM costs WHERE kind = ? AND ref = ?", kind, str(ref))


def topic_posts_split(topic_id: int) -> dict[str, float]:
    return _split("SELECT c.usd, c.detail FROM costs c JOIN posts p ON c.kind = 'post' AND c.ref = CAST(p.id AS TEXT) "
                  "WHERE p.topic_id = ?", topic_id)


def split_since(iso_date: str) -> dict[str, float]:
    return _split("SELECT usd, detail FROM costs WHERE created_at >= ?", iso_date)


def merge(*splits: dict[str, float]) -> dict[str, float]:
    out: dict[str, float] = {}
    for sp in splits:
        for k, v in sp.items():
            out[k] = out.get(k, 0.0) + v
    return out


# ---------- frente X ----------

def add_tweet(week_start: str, text: str, payload: dict, post_id: int | None = None) -> int:
    return execute("INSERT INTO tweets (week_start, post_id, status, text, payload, created_at) VALUES (?,?,?,?,?,?)",
                   week_start, post_id, "review", text, json.dumps(payload, ensure_ascii=False), now())


def tweet(tweet_id: int) -> dict:
    t = row("SELECT * FROM tweets WHERE id = ?", tweet_id)
    t["payload"] = json.loads(t["payload"] or "{}")
    t["buffer"] = json.loads(t["buffer"]) if t.get("buffer") else {}
    return t


def update_tweet(tweet_id: int, **fields: Any) -> None:
    for k, v in fields.items():
        if isinstance(v, (dict, list)):
            fields[k] = json.dumps(v, ensure_ascii=False)
    sets = ", ".join(f"{k} = ?" for k in fields)
    execute(f"UPDATE tweets SET {sets} WHERE id = ?", *fields.values(), tweet_id)


def week_tweets(week_start: str) -> list[dict]:
    """Tweets da semana que contam na cota (descartados não contam)."""
    return rows("SELECT id, status, post_id, text FROM tweets WHERE week_start = ? AND status != 'discarded' "
                "ORDER BY id", week_start)


def recent_tweets(limit: int = 30) -> list[str]:
    return [r["text"] for r in rows("SELECT text FROM tweets WHERE status != 'discarded' ORDER BY id DESC LIMIT ?", limit)]


def get_setting(key: str, default: str | None = None) -> str | None:
    r = row("SELECT value FROM settings WHERE key = ?", key)
    return r["value"] if r else default


def set_setting(key: str, value: str) -> None:
    execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            key, str(value))
