"""Fotos de capa e CTA conforme o layout da vez (brand.toml → [photos]).

- image = "none": nenhuma foto (layout só tipográfico).
- image = "illustration" (ou PHOTO_SOURCE=generate): gera com o gpt-image-2.
- image = "photo": busca grátis em alta resolução no Pexels (PEXELS_API_KEY), escolhida por visão pelo
  Claude Sonnet entre as candidatas; sem foto boa, cai para a biblioteca da marca (assets/photos).

Unsplash fica de fora: as diretrizes da API exigem hotlink em todo uso e vetam uso automatizado, e
uma foto composta numa arte publicada não tem como ficar em hotlink. O Pixabay grátis entrega no
máximo 1280 px, abaixo do mínimo do render em 2×.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

from . import claude, db, higgsfield, llm, runway
from .config import brand, cfg
from .render import renderer

log = logging.getLogger(__name__)

PEXELS = "https://api.pexels.com/v1/search"
CONF = brand.get("photos", {})
# Lado menor mínimo do original: render em 2× (2160 px de largura na foto sangrada).
MIN_SIDE = {"full": 2160, "half": 1400}
ORIENTATION = {"full": "portrait", "half": "landscape"}
PER_QUERY = 8
PAID = {"runway": runway, "higgsfield": higgsfield}  # geradores pagos; content["_media"] diz qual o post usa
MAX_CANDIDATES = 12


def source() -> str:
    """search | library | search_then_library | generate. Sem PEXELS_API_KEY a busca fica desligada."""
    if cfg.photo_source == "generate":
        return "generate"
    src = CONF.get("source", "search_then_library")
    return "library" if src.startswith("search") and not cfg.pexels_api_key else src


def queries(content: dict, layout: dict) -> list[str]:
    qs = [q for q in (content.get("photo_queries") or []) if q and q.strip()][:3]
    hint = layout.get("photo_query_hint")
    if hint and qs:
        qs = [f"{q} {hint}" if len(q) + len(hint) < 90 else q for q in qs]
    return qs or [content.get("photo_mood") or brand["visual"].get("photo_mood", "editorial photography")]


async def search(qs: list[str], area: str, avoid: set[str]) -> list[dict]:
    """Candidatas do Pexels com resolução suficiente, sem as usadas recentemente."""
    out, seen = [], set(avoid)
    async with httpx.AsyncClient(timeout=30, headers={"Authorization": cfg.pexels_api_key}) as http:
        for q in qs:
            try:
                r = await http.get(PEXELS, params={"query": q, "orientation": ORIENTATION.get(area, "portrait"),
                                                   "size": "medium", "per_page": 15})
                r.raise_for_status()
            except httpx.HTTPError as ex:
                log.warning("Pexels falhou para %r: %s", q, ex)
                continue
            n = 0
            for ph in r.json().get("photos", []):
                key = f"pexels-{ph['id']}"
                if key in seen or min(ph["width"], ph["height"]) < MIN_SIDE.get(area, 2160):
                    continue
                seen.add(key)
                out.append({"key": key, "source": "Pexels", "query": q, "width": ph["width"], "height": ph["height"],
                            "download": ph["src"]["original"] + "?auto=compress&cs=tinysrgb&w=2400",
                            "thumb": ph["src"]["medium"], "alt": ph.get("alt") or "",
                            "author": ph.get("photographer") or "", "author_url": ph.get("photographer_url") or "",
                            "page_url": ph.get("url") or ""})
                n += 1
                if n >= PER_QUERY:
                    break
    return out[:MAX_CANDIDATES]


class PhotoRank(BaseModel):
    ranking: list[int] = Field(description="Índices das fotos (começando em 1), da melhor para a pior. Deixe de fora as que não servem")
    reason: str = Field(description="Por que a primeira foi escolhida, em uma frase")


RANK = """Escolha a foto da capa de um post da marca {brand}.

Post: {title}
Assunto: {lead}
Atmosfera fotográfica da marca: {mood}
Layout da capa: {area}
{avoid}
Critérios, nesta ordem: 1) combina com o assunto sem clichê literal; 2) segue a atmosfera da marca;
3) tem área calma para o título (céu, parede, fundo desfocado), sem texto, logos ou marcas d'água;
4) qualidade editorial (nada de banco de imagem posado). Deixe de fora as que não servem.
As fotos estão numeradas na ordem em que aparecem."""


async def rank(cands: list[dict], content: dict, layout: dict, tmp: Path) -> tuple[list[dict], str]:
    """Ordena as candidatas por visão (Claude Sonnet). Sem Claude, mantém a ordem de relevância do Pexels."""
    if not cands or not claude.enabled():
        return cands, ""
    tmp.mkdir(parents=True, exist_ok=True)
    blocks: list = []
    shown = []
    async with httpx.AsyncClient(timeout=30) as http:
        for c in cands:
            try:
                r = await http.get(c["thumb"])
                r.raise_for_status()
                f = tmp / f"{c['key']}-thumb.jpg"
                f.write_bytes(r.content)
                blocks.append(await asyncio.to_thread(claude.image_block, f, 320))
                shown.append(c)
            except Exception as ex:
                log.warning("miniatura %s falhou: %s", c["key"], ex)
    if not shown:
        return cands, ""
    cover = content["slides"][0]
    area = {"full": "foto sangrada no fundo, título por cima", "half": "foto na metade de cima, texto embaixo"}
    avoid = CONF.get("avoid") or []
    text = RANK.format(brand=brand["identity"]["name"], title=cover.get("title", "").replace("\n", " "),
                       lead=cover.get("lead") or content.get("alt_text", ""),
                       mood=brand["visual"].get("photo_mood", ""), area=area.get(layout.get("image_area", "full"), ""),
                       avoid=f"Evite: {'; '.join(avoid)}." if avoid else "")
    try:
        res = await claude.structured("Você é editor de fotografia.", [{"type": "text", "text": text}, *blocks],
                                      PhotoRank, model=cfg.reviewer_model, agent="photos", effort="low",
                                      max_tokens=2000)
    except claude.Unavailable as ex:
        log.warning("escolha de foto sem Claude: %s", ex)
        return shown, ""
    ordered = [shown[i - 1] for i in dict.fromkeys(res.ranking) if 1 <= i <= len(shown)]
    return ordered, res.reason


async def download(c: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{c['key']}.jpg"
    if not path.exists():
        async with httpx.AsyncClient(timeout=120, follow_redirects=True) as http:
            r = await http.get(c["download"])
            r.raise_for_status()
            path.write_bytes(r.content)
    return path


def credit(c: dict, slot: str) -> dict:
    return {"slot": slot, "source": c["source"], "author": c["author"], "author_url": c["author_url"],
            "page_url": c["page_url"]}


async def generate(content: dict, out_dir: Path) -> tuple[Path, Path]:
    paths = []
    for name in ("cover", "cta"):
        p = out_dir / f"photo-{name}.png"
        await llm.generate_image(
            f"{brand['visual'].get('photo_mood', 'Fotografia editorial')}, sem texto, alta resolução. "
            f"Atmosfera: {content['photo_mood']}. "
            f"Variação para {'abertura' if name == 'cover' else 'encerramento'}.", p)
        paths.append(p)
    return paths[0], paths[1]


async def for_layout(content: dict, layout: dict, out_dir: Path) -> tuple[tuple[Path | None, Path | None], dict]:
    """(capa, CTA) para o layout e um registro {'credits', 'pool', 'reason'} das fotos buscadas na web.
    (None, None) quando o layout não usa imagem ou nada serviu."""
    if layout["image"] == "none":
        return (None, None), {}
    media = content.get("_media")
    if gen := PAID.get(media):
        rw = content.setdefault(f"_{media}", {gen.SPENT: 0})
        try:
            cover, c1 = await gen.image(content, out_dir / "photos" / f"{media}-cover.png", "Opening shot")
            rw[gen.SPENT] += c1  # já gasto, mesmo que a próxima falhe
            cta, c2 = await gen.image(content, out_dir / "photos" / f"{media}-cta.png",
                                      "Closing shot of the same scene, different angle")
            rw[gen.SPENT] += c2
            made = {"source": gen.NAME, "author": "gerada", "author_url": "", "page_url": ""}
            return (cover, cta), {"credits": [{**made, "slot": "capa"}, {**made, "slot": "CTA"}], "pool": []}
        except runway.RunwayError as ex:  # sem crédito ou falha: o post segue no caminho free
            log.warning("%s falhou nas fotos, segue no free: %s", gen.NAME, ex)
            rw["error"] = str(ex)
    src = source()
    if layout["image"] == "illustration" or src == "generate":
        return await generate(content, out_dir), {}
    if src.startswith("search"):
        avoid = {Path(p).stem for p in db.recent_photos(30)}
        area = layout.get("image_area", "full")
        cands = await search(queries(content, layout), area, avoid)
        ordered, reason = await rank(cands, content, layout, out_dir / "photo-candidates")
        got: list[tuple[dict, Path]] = []
        while ordered and len(got) < 2:  # download que falha passa para a próxima candidata
            c = ordered.pop(0)
            try:
                got.append((c, await download(c, out_dir / "photos")))
            except httpx.HTTPError as ex:
                log.warning("download da foto %s falhou: %s", c["key"], ex)
        if got:
            (cover_c, cover), (cta_c, cta) = got[0], got[-1]
            return (cover, cta), {"credits": [credit(cover_c, "capa"), credit(cta_c, "CTA")],
                                  "pool": ordered, "reason": reason}
        log.info("busca de fotos sem candidata boa (%s)", ", ".join(queries(content, layout)))
        if src == "search":
            return (None, None), {}
    return renderer.pick_photos(db.recent_photos()), {}


async def next_cover(content: dict, out_dir: Path) -> tuple[Path, dict] | None:
    """Próxima candidata já coletada para a capa (botão Outra foto): sem nova busca, custo zero."""
    info = content.get("_photo") or {}
    pool = list(info.get("pool") or [])
    path = None
    while pool and not path:
        c = pool.pop(0)
        try:
            path = await download(c, out_dir / "photos")
        except httpx.HTTPError as ex:
            log.warning("download da foto %s falhou: %s", c["key"], ex)
    if not path:
        return None
    credits = [credit(c, "capa")] + [x for x in info.get("credits", []) if x["slot"] != "capa"]
    return path, {**info, "credits": credits, "pool": pool}


def credit_line(info: dict | None) -> str:
    """'Fotos: capa Nome (Pexels) · CTA Nome (Pexels)' para a prévia."""
    cs = (info or {}).get("credits") or []
    return " · ".join(f"{c['slot']} {c['author'] or 'autor desconhecido'} ({c['source']})" for c in cs)
