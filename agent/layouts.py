"""Layouts por rede (brand.toml → [instagram] e [linkedin]) e o rodízio entre eles.

Um layout muda principalmente a capa (Instagram) ou a peça inteira (LinkedIn). Os templates ficam em
brands/<slug>/layouts/<rede>/<id>/ (feitos no setup a partir das referências da empresa) ou, com o mesmo
id, nos layouts prontos do kit em agent/render/layouts/. O layout de cada post fica em
content["_layout"] = {"instagram": id, "linkedin": id}.
"""
from __future__ import annotations

import json

from . import db
from .config import brand

# Layouts prontos do kit. Uma marca pode usá-los pelo id ou sobrescrever qualquer campo em [[<rede>.layouts]].
KIT = {
    "instagram": {
        # padrao: o de sempre (capa com foto ou só texto, conforme visual.cover_photo); a foto vai também no CTA.
        "padrao": {"name": "padrão", "image": "photo", "image_area": "full",
                   "desc": "o de antes da 1.2: foto (ou só texto, com cover_photo = false)"},
        "foto-cheia": {"name": "foto cheia", "image": "photo", "image_area": "full",
                       "desc": "foto sangrada com véu e título embaixo"},
        "tipografico": {"name": "tipográfico", "image": "none", "desc": "só texto grande no fundo escuro da marca"},
        "split": {"name": "foto e texto", "image": "photo", "image_area": "half",
                  "desc": "foto na metade de cima, texto embaixo"},
    },
    "linkedin": {
        "documento": {"name": "documento", "format": "document", "size": "1080x1350", "image": "none",
                      "desc": "PDF denso: abertura escura, páginas numeradas e fechamento"},
        "destaque": {"name": "destaque", "format": "single", "size": "1200x1500", "image": "photo",
                     "image_area": "full", "desc": "1 imagem: foto com o insight principal"},
        "texto": {"name": "só texto", "format": "text", "image": "none", "desc": "só a legenda, sem arte"},
        # Infográfico editorial (título grande + gráfico comparativo): imagem única ou capa de um documento
        "infografico": {"name": "infográfico", "format": "single", "size": "1080x1350", "image": "none", "chart": True,
                        "desc": "1 imagem: título grande e gráfico comparativo com legenda"},
        "infografico-doc": {"name": "infográfico + documento", "format": "document", "size": "1080x1350",
                            "image": "none", "chart": True,
                            "desc": "PDF: capa em infográfico e, depois, as páginas com os detalhes"},
    },
}
DEFAULT_ROTATION = {"instagram": ["padrao"], "linkedin": []}  # LinkedIn sem [linkedin]: recebe o carrossel


def _section(network: str) -> dict:
    return brand.get(network) or {}


def catalog(network: str) -> dict[str, dict]:
    """Layouts conhecidos da rede: os do kit + os da marca (que podem sobrescrever os do kit)."""
    out = {k: {"id": k, **v} for k, v in KIT[network].items()}
    for lay in _section(network).get("layouts", []):
        out[lay["id"]] = {**out.get(lay["id"], {}), **lay}
    for lay in out.values():
        lay.setdefault("name", lay["id"])
        lay.setdefault("image", "none")
        if network == "linkedin":
            lay.setdefault("format", "document")
            lay.setdefault("size", "1080x1350")
    return out


def rotation(network: str) -> list[str]:
    return list(_section(network).get("rotation") or DEFAULT_ROTATION[network])


def enabled(network: str) -> bool:
    return bool(rotation(network))


def get(network: str, layout_id: str | None) -> dict | None:
    rot = rotation(network)
    if not rot:
        return None
    cat = catalog(network)
    return cat.get(layout_id or "") or cat[rot[0]]


def of(content: dict, network: str) -> dict | None:
    """Layout do post (posts antigos, sem _layout, usam o primeiro do rodízio)."""
    return get(network, (content.get("_layout") or {}).get(network))


def _last_used(network: str) -> str | None:
    # Post esperando aprovação também conta: dois posts da mesma semana não saem com a mesma capa.
    for r in db.rows("SELECT content FROM posts WHERE status IN ('review', 'approved', 'published') "
                     "ORDER BY id DESC LIMIT 20"):
        lid = (json.loads(r["content"]).get("_layout") or {}).get(network)
        if lid:
            return lid
    return None


def following(network: str, after: str | None) -> str | None:
    rot = rotation(network)
    if not rot:
        return None
    if after not in rot:
        return rot[0]
    return rot[(rot.index(after) + 1) % len(rot)]


def assign() -> dict:
    """Layouts do próximo post, um por rede: o seguinte ao do último post no rodízio."""
    return {n: lid for n in ("instagram", "linkedin") if (lid := following(n, _last_used(n)))}


def without_photo(network: str, current: str, photo: bool = False) -> str | None:
    """Próximo layout do rodízio que não precisa de foto real (quando a busca não achou foto boa) ou,
    com photo=True, o próximo que usa foto (post com Runway)."""
    rot = rotation(network)
    cat = catalog(network)
    start = rot.index(current) if current in rot else -1
    for k in range(1, len(rot) + 1):
        lid = rot[(start + k) % len(rot)]
        if (cat[lid]["image"] == "photo") == photo:
            return lid
    return None


def prompt_hint(layout: dict) -> str:
    """O que quem escreve o post precisa saber da capa da vez."""
    size = {"photo": "título curto (até ~45 caracteres): a foto divide o espaço com o texto",
            "none": "a capa é só tipografia: o título pode ser um pouco mais longo (até ~70 caracteres) e forte"}
    return f"Capa no layout '{layout['name']}': {layout.get('copy_hint') or size.get(layout['image'], size['none'])}."
