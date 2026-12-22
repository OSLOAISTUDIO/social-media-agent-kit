"""Limpeza diária: peças de posts antigos no volume (runs/) e no Supabase Storage (RETENTION_DAYS).

Só sai o que é deste agente e já terminou: tema com post esperando você, aprovado ou agendado fica inteiro.
A cópia final das peças publicadas (ARCHIVE_DIR) nunca é apagada.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from datetime import datetime, timedelta

import httpx

from . import db
from .config import cfg

log = logging.getLogger(__name__)
# Pastas criadas por publisher.publish e retry_failed: <data>-<post>-<slug>[-retry]
UPLOAD_RX = re.compile(r"^\d{8}(?:\d{4})?-(\d{4,})-(.+?)(?:-retry)?$")
SUBFOLDERS = ("feed", "storie", "linkedin")


def _naive(iso: str) -> datetime:
    dt = datetime.fromisoformat(iso)
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def expired_topics(cutoff: datetime) -> set[int]:
    """Temas cujos posts já terminaram e não têm nenhuma data depois de `cutoff`."""
    keep, seen = set(), {}
    for r in db.rows("SELECT id, topic_id, status, created_at, published_at, metricool FROM posts ORDER BY id"):
        seen[r["topic_id"]] = r["status"]  # fica o status da última versão
        dates = [r["created_at"], r["published_at"], json.loads(r["metricool"] or "{}").get("when")]
        if r["status"] in ("review", "approved") or any(d and _naive(d) >= cutoff for d in dates):
            keep.add(r["topic_id"])
    return {t for t, last in seen.items() if t not in keep and last != "changes"}


def clean_runs(topics: set[int]) -> int:
    n = 0
    for d in cfg.runs_dir.iterdir():
        m = re.match(r"(\d{4,})-", d.name)
        if m and int(m.group(1)) in topics and d.is_dir() and not d.is_symlink():
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n


async def _list(http: httpx.AsyncClient, prefix: str) -> list[str]:
    names: list[str] = []
    while True:
        r = await http.post(f"{cfg.supabase_url}/storage/v1/object/list/{cfg.supabase_bucket}",
                            json={"prefix": prefix, "limit": 1000, "offset": len(names)})
        r.raise_for_status()
        page = [x["name"] for x in r.json()]
        names += page
        if len(page) < 1000:
            return names


async def clean_storage(topics: set[int]) -> int:
    """Apaga do bucket as pastas dos posts vencidos. O bucket pode ser dividido com outra marca ou sistema:
    só entra a pasta cujo número E slug batem com um post deste banco."""
    slugs = {}
    for r in db.rows("SELECT id, topic_id, content FROM posts"):
        if r["topic_id"] in topics:
            slugs[r["id"]] = json.loads(r["content"]).get("slug")
    if not slugs or cfg.can_publish():
        return 0
    n = 0
    async with httpx.AsyncClient(timeout=60, headers={"Authorization": f"Bearer {cfg.supabase_key}"}) as http:
        for folder in await _list(http, ""):
            m = UPLOAD_RX.match(folder)
            if not m or not slugs.get(int(m.group(1))) or slugs[int(m.group(1))] != m.group(2):
                continue
            files = [f"{folder}/{f}" for f in await _list(http, folder) if f not in SUBFOLDERS]
            for sub in SUBFOLDERS:
                files += [f"{folder}/{sub}/{f}" for f in await _list(http, f"{folder}/{sub}")]
            if files:
                r = await http.request("DELETE", f"{cfg.supabase_url}/storage/v1/object/{cfg.supabase_bucket}",
                                       json={"prefixes": files})
                r.raise_for_status()
                n += 1
    return n


async def run() -> tuple[int, int]:
    """(pastas apagadas no volume, pastas apagadas no Supabase)."""
    if cfg.retention_days <= 0:
        return 0, 0
    topics = expired_topics(datetime.now() - timedelta(days=cfg.retention_days))
    if not topics:
        return 0, 0
    out = await clean_storage(topics)
    runs = await asyncio.to_thread(clean_runs, topics)
    if runs or out:
        log.info("limpeza: %d pastas de trabalho e %d no Supabase, com mais de %d dias", runs, out, cfg.retention_days)
    return runs, out
