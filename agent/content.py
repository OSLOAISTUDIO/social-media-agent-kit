"""Criação e revisão do post: plano revisado → texto (modelo) → guarda de linguagem → editor-chefe →
Agent Vídeo (opcional) → render → checagem de layout → Revisor (1 pedido de ajuste) → humano."""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from pathlib import Path

from . import db, illustration, layouts, llm, photos, prompts, reviewer, runway, video
from .config import brand, cfg
from .models import Captions, EditorialReview, LinkedInPiece, PostContent
from .render import renderer

log = logging.getLogger(__name__)
PAID = photos.PAID  # em _save, `photos` é o parâmetro

# Regras de linguagem da marca verificáveis por máquina (brand.toml → [language]).
LANG = brand.get("language", {})
BANNED = LANG.get("banned", [])
ALL_CHECKS = {
    "travessao": (re.compile(r"—|–|\s--\s"), "travessão como pausa"),
    "exclamacao": (re.compile(r"!"), "exclamação"),
    "paralelismo": (re.compile(r"\bnão (é|são|se trata)\b[^.;]{0,80}?,\s*(é|são|e sim)\b", re.I),
                    "paralelismo negativo ('não é X, é Y')"),
    "dicotomia": (re.compile(r"\bmais do que\b[^.]{0,60},\s", re.I), "dicotomia de efeito ('mais do que A, B')"),
}
CHECKS = [ALL_CHECKS[k] for k in LANG.get("checks", []) if k in ALL_CHECKS]
if LANG.get("brand_regex"):
    CHECKS.append((re.compile(LANG["brand_regex"]), LANG.get("brand_regex_msg", "grafia do nome da marca")))
# Regra fixa do kit: a referência enviada (vídeo, link, texto) é matéria-prima e não aparece na peça
CHECKS.append((re.compile(r"\b(n?este|n?esse|deste|desse|segundo o|conforme o|de acordo com o|como diz o)\s+"
                          r"(v[íi]deo|autor|youtuber|apresentador|palestrante|canal do youtube)\b", re.I),
               "menção à referência (fale do assunto, sem citar vídeo, autor ou canal)"))
REF_SOURCE = re.compile(r"\bv[íi]deo\b|transcri|texto enviado|youtu\.be|youtube\.com", re.I)

META = ("_review", "_reviewer", "_video", "_layout", "_photo", "_layout_note", "_media", "_runway", "_higgsfield")  # sobrevivem às reescritas e ao render


def clean(content: dict) -> dict:
    """Remove metadados internos (_render, _pillar...) e o slide animado antes de mandar ao modelo de
    texto (ele não conhece o layout 'motion'; o slide volta ao lugar com video.carry)."""
    out = {k: v for k, v in video.strip(content).items() if not k.startswith("_")}
    # posts anteriores à 1.6 ainda guardam os microlabels, que não existem mais nas peças
    return {**out, "slides": [{k: v for k, v in s.items() if k not in ("eyebrow", "tag")} for s in out["slides"]]}


def _banned(text: str) -> list[str]:
    """Palavras a evitar presentes no texto, por início de palavra ('ia' não acusa 'dia')."""
    low = text.lower()
    return [w for w in BANNED if re.search(rf"(?<!\w){re.escape(w.lower())}", low)]


def slugify(text: str) -> str:
    """Só a-z, 0-9 e hífen: o slug vira nome de pasta e caminho no Supabase, que recusa acentos."""
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s)[:60].strip("-") or "post"


def _texts(content: dict) -> list[tuple[str, str]]:
    out = [("caption_instagram", content["caption_instagram"]), ("caption_linkedin", content["caption_linkedin"])]
    for i, s in enumerate(content["slides"], 1):
        for k in ("title", "lead", "body"):
            if s.get(k):
                out.append((f"slide {i} {k}", s[k]))
        for it in s.get("items") or []:
            out += [(f"slide {i} item", it["title"]), (f"slide {i} item", it["text"])]
        for m in s.get("metrics") or []:
            out.append((f"slide {i} metric", m["label"]))
        for lb in s.get("visual_labels") or []:
            out.append((f"slide {i} rótulo do diagrama", lb))
    return out


def language_violations(content: dict) -> list[str]:
    found = []
    for where, text in _texts(content):
        for rx, label in CHECKS:
            if m := rx.search(text):
                found.append(f"- {where}: {label} em \"…{text[max(0, m.start() - 40): m.end() + 40]}…\"")
        found += [f"- {where}: palavra a evitar '{w}'" for w in _banned(text)]
    return found


def _structure_problems(content: dict) -> list[str]:
    s = video.strip(content)["slides"]  # o slide animado é extra e não conta nas regras de estrutura
    p = []
    if not s or s[0]["layout"] != "cover":
        p.append("o primeiro slide precisa ser 'cover'")
    if s and s[-1]["layout"] != "cta":
        p.append("o último slide precisa ser 'cta'")
    if not 5 <= len(s) <= 10:
        p.append("o carrossel precisa ter entre 5 e 10 slides")
    for i, sl in enumerate(s, 1):
        need = {"big_number": "big", "metrics": "metrics", "list": "items", "bars": "bars", "line": "series",
                "illustration": "visual_brief"}.get(sl["layout"])
        if need and not sl.get(need):
            p.append(f"slide {i} ({sl['layout']}) está sem '{need}'")
        if REF_SOURCE.search(sl.get("source") or ""):
            p.append(f"slide {i}: 'source' cita a referência enviada; use a fonte pública do dado ou tire o número e o source")
    # Legendas não citam fontes (as fontes vão para o humano no Telegram).
    for cap in ("caption_instagram", "caption_linkedin"):
        if re.search(r"\bfontes?\s*:", content.get(cap) or "", re.I):
            p.append(f"{cap} cita fonte: tire a fonte da legenda (ela aparece só na aprovação no Telegram)")
    # Regra fixa: todo post tem 1 slide de ilustração/diagrama no meio do carrossel.
    ill = [i for i, sl in enumerate(s) if sl["layout"] == "illustration"]
    if len(ill) != 1:
        p.append(f"o post precisa de exatamente 1 slide 'illustration' (tem {len(ill)})")
    elif not 2 <= ill[0] <= len(s) - 3:
        p.append("o slide 'illustration' precisa ficar no meio: depois do 2º slide e antes do penúltimo")
    return p


async def _ask(prompt: str, keep: dict | None = None) -> dict:
    """Pede o post completo ao modelo de texto. keep: versão anterior, de onde volta o slide animado."""
    res = await llm.structured(prompts.base_instructions(), prompt, PostContent, brand_files=True,
                               effort=cfg.content_reasoning_effort)
    out = res.model_dump()
    return video.carry(out, keep) if keep else out


async def _editorial(content: dict, topic: dict, rounds: int = 2) -> dict:
    """Editor-chefe: nota cada critério e reescreve até aprovar (8+ em tudo), no máximo `rounds` vezes."""
    review = None
    for _ in range(rounds):
        review = await llm.structured(
            prompts.base_instructions(),
            prompts.EDITOR.format(topic=json.dumps(topic, ensure_ascii=False),
                                  current=json.dumps(clean(content), ensure_ascii=False)),
            EditorialReview, effort=cfg.content_reasoning_effort)
        log.info("revisão editorial: %s", {c.criterion[:20]: c.score for c in review.scores})
        if review.approved:
            break
        content = await _polish(video.carry(review.content.model_dump(), content))
    notes = {c.criterion: c.score for c in review.scores} if review else {}
    content["_review"] = {"approved": bool(review and review.approved), "scores": notes,
                          "min": min(notes.values()) if notes else None}
    return content


async def _polish(content: dict) -> dict:
    """Até 2 rodadas de correção de estrutura e linguagem."""
    for _ in range(2):
        problems = _structure_problems(content) + language_violations(content)
        if not problems:
            break
        log.info("corrigindo %d problemas", len(problems))
        content = await _ask(prompts.LANGUAGE_FIX.format(
            violations="\n".join(problems), current=json.dumps(clean(content), ensure_ascii=False)), keep=content)
    return content


async def _render_checked(content: dict, pillar: str, photos, out_dir: Path) -> tuple[dict, dict]:
    """Renderiza; se algum slide estourar a área, pede versão mais curta (até 2 vezes)."""
    cache = out_dir.parent / "illustrations"
    for attempt in range(3):
        content = await illustration.ensure(content, cache)
        result = await renderer.render(content, pillar, photos, out_dir)
        if not result["overflow"] or attempt == 2:
            return content, result
        log.info("slides estourados: %s", result["overflow"])
        short = await _ask(prompts.SHORTEN.format(
            ids=", ".join(result["overflow"]), current=json.dumps(clean(content), ensure_ascii=False)), keep=content)
        # o modelo só devolve texto: layout, fotos e demais metadados voltam para o próximo render
        content = {**{k: v for k, v in content.items() if k.startswith("_")}, **await _polish(short)}
    return content, result


async def _photos(content: dict, out_dir: Path):
    """Fotos do layout da vez. Layout com foto sem foto boa: troca pelo próximo layout sem foto do rodízio."""
    lay = layouts.of(content, "instagram")
    pics, info = await photos.for_layout(content, lay, out_dir)
    content.pop("_photo", None)
    if info:
        content["_photo"] = info
    if lay["image"] == "photo" and not pics[0] and (alt := layouts.without_photo("instagram", lay["id"])):
        content["_layout"] = {**(content.get("_layout") or {}), "instagram": alt}
        content["_layout_note"] = (f"Nenhuma foto boa para o layout {lay['name']}: o post saiu no layout "
                                   f"{layouts.get('instagram', alt)['name']}.")
        return (await photos.for_layout(content, layouts.get("instagram", alt), out_dir))[0]  # sem foto ou ilustração
    return pics


def _carry(new: dict, old: dict, photos_kept: bool = True) -> dict:
    """Layout (e o registro das fotos, se elas foram mantidas) passam para a nova versão do post."""
    for k in ("_layout", "_layout_note", "_media") + (("_photo", "_runway", "_higgsfield") if photos_kept else ()):
        if k in old:
            new[k] = old[k]
    return new


def _brief(topic: dict) -> dict:
    """Tema para quem escreve. Com referência enviada, sem os links dela: servem só para o humano conferir."""
    if not topic.get("_refs"):
        return dict(topic)
    out = {k: v for k, v in topic.items() if k != "sources"}
    out["data_points"] = [d["fact"] for d in topic.get("data_points") or []]
    return out


async def create(topic_id: int, media: str = "free") -> int:
    """media: "runway" ou "higgsfield" (fotos geradas e capa animada, pagos) ou "free" (Pexels/biblioteca e Agent Vídeo)."""
    topic = _brief(db.topic(topic_id)["payload"])
    draft = db.draft(topic_id)
    if draft.get("content") and draft["media"] == media:  # parou depois da escrita: retoma do render
        return await _review_post(await _save(topic_id, topic["pillar"], draft["content"], version=1), topic)
    # Revisor, etapa 2: a ideia de como montar o post. O pedido de ajuste vira orientação obrigatória.
    plan_rv = await reviewer.review_plan(topic)
    brief = dict(topic)
    if plan_rv and plan_rv["verdict"] == "ajustar" and plan_rv["change_request"]:
        brief["orientacoes_obrigatorias_do_revisor"] = plan_rv["change_request"]
        plan_rv["applied"] = True
    lay = layouts.assign()
    if media in PAID and layouts.get("instagram", lay.get("instagram"))["image"] != "photo":
        # Runway ou Higgsfield pedido para este post: usa o próximo layout com foto (o rodízio segue dele)
        lay["instagram"] = layouts.without_photo("instagram", lay["instagram"], photo=True) or lay["instagram"]
    brief["capa_deste_post"] = layouts.prompt_hint(layouts.get("instagram", lay.get("instagram")))
    topic_json = json.dumps(brief, ensure_ascii=False, indent=1)
    content = await _ask(prompts.CONTENT.format(topic=topic_json, design=prompts.design(), site=cfg.site_url))
    content = await _polish(content)
    content = await _editorial(content, brief)
    content = await _with_video(content, topic)
    content["_reviewer"] = {"plan": plan_rv} if plan_rv else {}
    content["_layout"] = lay
    content["_media"] = media
    db.save_draft(topic_id, media=media, content=content)
    post_id = await _save(topic_id, topic["pillar"], content, version=1)
    return await _review_post(post_id, topic)


async def _with_video(content: dict, topic: dict, feedback: str | None = None) -> dict:
    """Agent Vídeo: decide se o carrossel ganha um slide animado (e escreve a animação)."""
    if video.active() and len(video.strip(content)["slides"]) >= video.MAX_SLIDES:
        content = video.strip(content)
        content["_video"] = {"needed": False, "reason": f"o carrossel já tem {video.MAX_SLIDES} slides, o máximo do Instagram"}
        return content
    vp = await video.plan(content, topic, feedback)
    if vp and vp.needed:
        return video.insert(content, vp)
    content = video.strip(content)
    if vp:  # decidiu que não precisa: a prévia mostra o motivo
        content["_video"] = {"needed": False, "reason": vp.reason}
    else:
        content.pop("_video", None)
    return content


async def _review_post(post_id: int, topic: dict) -> int:
    """Revisor, etapa 3: lê o post pronto (texto + peças). Se pedir ajuste, aplica UMA vez e segue
    para o humano sem nova rodada. Devolve o id do post que vai para aprovação."""
    p = db.post(post_id)
    c = p["content"]
    rv = await reviewer.review_post(c, topic, c["_render"]["feed"],
                                    linkedin=(c["_render"].get("linkedin") or {}).get("images"))
    if rv is None:
        return post_id
    info = c.get("_reviewer") or {}
    info["post"] = {"verdict": rv.verdict, "issues": rv.issues[:5], "applied": False,
                    "scores": {x.criterion: x.score for x in rv.scores}}
    if rv.verdict != "ajustar" or not rv.change_request:
        c["_reviewer"] = info
        db.update_post(post_id, content=c)
        return post_id
    new = await _ask(prompts.REVISION.format(
        feedback=f"Pedido do Revisor (obrigatório): {rv.change_request}", topic=json.dumps(topic, ensure_ascii=False),
        current=json.dumps(clean(c), ensure_ascii=False)), keep=c)
    new = _carry(await _polish(new), c)
    info["post"]["applied"] = True
    new["_reviewer"] = info
    if c.get("_review"):
        new["_review"] = c["_review"]
    new_id = await _save(p["topic_id"], c.get("_pillar") or topic["pillar"], new, p["version"],
                         photos=p["photos"], tag="revisor")
    db.update_post(post_id, status="superseded")
    return new_id


VIDEO_WORDS = re.compile(r"v[íi]deo|anima[çc]", re.I)
LINKEDIN_WORDS = re.compile(r"linked\s?in", re.I)
LINKEDIN_START = re.compile(r"\s*(só\s+)?no linked\s?in\b", re.I)
INSTAGRAM_WORDS = re.compile(r"instagram|carrossel|stor(y|ies)|legenda", re.I)
SLIDE_WORDS = re.compile(r"capa|slide", re.I)  # ambíguas: a peça do LinkedIn também tem capa e páginas


def linkedin_only(feedback: str) -> bool:
    """Pedido de ajuste só da peça do LinkedIn ("no LinkedIn, ..."), sem tocar no carrossel."""
    return bool(layouts.enabled("linkedin") and LINKEDIN_WORDS.search(feedback)
                and not INSTAGRAM_WORDS.search(feedback)
                and (LINKEDIN_START.match(feedback) or not SLIDE_WORDS.search(feedback)))


async def revise(post_id: int, feedback: str) -> int:
    old = db.post(post_id)
    topic = _brief(db.topic(old["topic_id"])["payload"])
    li = layouts.of(old["content"], "linkedin")
    if linkedin_only(feedback) and li and li["format"] != "text":
        # só a peça do LinkedIn é refeita; carrossel, fotos e legendas ficam
        c = {k: v for k, v in old["content"].items() if k != "_render"}
        new_id = await _save(old["topic_id"], topic["pillar"], c, old["version"] + 1, photos=old["photos"],
                             li_feedback=feedback)
        db.update_post(post_id, status="changes", feedback=feedback)
        return new_id
    about_video = bool(VIDEO_WORDS.search(feedback))
    content = await _ask(prompts.REVISION.format(
        feedback=feedback, topic=json.dumps(topic, ensure_ascii=False),
        current=json.dumps(clean(old["content"]), ensure_ascii=False)), keep=None if about_video else old["content"])
    content = await _polish(content)
    # Revisão editorial também na nova versão, com as orientações do humano como obrigatórias.
    content = await _editorial(content, {**topic, "orientacoes_do_humano_obrigatorias": feedback}, rounds=1)
    if about_video:  # o humano falou do vídeo: o Agent Vídeo refaz (ou tira) com a orientação
        content = await _with_video(content, topic, feedback)
    keep_photos = "foto" not in feedback.lower() and "imagem" not in feedback.lower()
    content = _carry(content, old["content"], keep_photos)
    new_id = await _save(old["topic_id"], topic["pillar"], content, old["version"] + 1,
                         photos=old["photos"] if keep_photos else None)
    # só agora: se algo falhar antes, a versão anterior continua esperando aprovação
    db.update_post(post_id, status="changes", feedback=feedback)
    return await _review_post(new_id, topic)


def _caption_problems(c: dict) -> list[str]:
    p = [v for v in language_violations(c) if v.startswith("- caption")]
    for cap in ("caption_instagram", "caption_linkedin"):
        if not prompts.CAPTIONS_CITE_SOURCES and re.search(r"\bfontes?\s*:", c.get(cap) or "", re.I):
            p.append(f"- {cap}: cita fonte (as fontes ficam só no Telegram)")
    return p


async def new_captions(post_id: int, direction: str | None = None) -> None:
    """Legendas novas para o mesmo post (botão "Outra legenda" ou "Direcionar legenda").
    Guarda de linguagem + Revisor (1 pedido de ajuste); slides e peças não mudam."""
    p = db.post(post_id)
    c = p["content"]
    t = db.topic(p["topic_id"])
    base = dict(topic=json.dumps({k: v for k, v in _brief(t["payload"]).items() if not k.startswith("_")}, ensure_ascii=False),
                post=json.dumps({"slides": clean(c)["slides"]}, ensure_ascii=False),
                current=json.dumps({"caption_instagram": c["caption_instagram"],
                                    "caption_linkedin": c["caption_linkedin"]}, ensure_ascii=False),
                direction=direction or "Crie uma alternativa claramente diferente das atuais (outro gancho, outra abertura).")

    async def write(extra: str = "") -> Captions:
        return await llm.structured(prompts.base_instructions(), prompts.CAPTIONS.format(**base) + extra, Captions,
                                    brand_files=True, effort=cfg.content_reasoning_effort)

    caps = await write()
    probs = _caption_problems({**c, **caps.model_dump()})
    if probs:
        caps = await write("\n\n# Corrija também\n" + "\n".join(probs))
    rv = await reviewer.review_text("as legendas do post (Instagram e LinkedIn)",
                                    json.dumps(caps.model_dump(), ensure_ascii=False),
                                    f"Post: {base['post'][:6000]}\nOrientação do humano: {direction or '-'}",
                                    "legenda do Instagram curta e com abertura forte; LinkedIn mais analítica; "
                                    f"chamada final clara; {prompts.CAPTION_SOURCE_RULE}.")
    note = None
    if rv:
        note = {"verdict": rv.verdict, "issues": rv.issues[:3], "applied": False}
        if rv.verdict == "ajustar" and rv.change_request:
            caps = await write(f"\n\n# Pedido do Revisor (obrigatório)\n{rv.change_request}")
            note["applied"] = True
    c["caption_instagram"], c["caption_linkedin"] = caps.caption_instagram, caps.caption_linkedin
    info = c.get("_reviewer") or {}
    if note:
        info["captions"] = note
    c["_reviewer"] = info
    db.update_post(post_id, content=c)


async def _save(topic_id: int, pillar: str, content: dict, version: int, photos: list[str] | None = None,
                tag: str = "", li_feedback: str | None = None) -> int:
    slug = content["slug"] = slugify(content["slug"])
    out_dir = cfg.runs_dir / f"{topic_id:04d}-{content['slug']}" / f"v{version}{'-' + tag if tag else ''}"
    out_dir.mkdir(parents=True, exist_ok=True)
    if layouts.of(content, "instagram")["image"] == "none":
        pics = (None, None)
    elif photos and len(photos) == 2 and all(Path(p).exists() for p in photos):
        pics = (Path(photos[0]), Path(photos[1]))
    else:
        pics = await _photos(content, out_dir)
    li_piece = None if li_feedback else content.get("_linkedin")
    meta = {k: content[k] for k in META if k in content}
    content, result = await _render_checked(content, pillar, pics, out_dir)
    content["slug"] = slug  # a versão encurtada pode trazer outro
    # Slide animado: grava o MP4 a partir da peça renderizada (Instagram); o PNG é o pôster.
    mi = video.motion_index(content)
    if mi is not None:
        try:
            mp4 = await video.record(out_dir / "pecas.html", f"slide-{mi + 1:02d}",
                                     out_dir / "feed" / f"carrossel-{mi + 1:02d}.mp4",
                                     int(content["slides"][mi].get("motion_seconds") or cfg.video_seconds))
        except Exception as ex:  # sem o MP4 o slide sai como imagem; o post não pode parar por isso
            log.warning("gravação do slide animado falhou: %s", ex)
            mp4 = None
        result["video"] = {"index": mi, "mp4": str(mp4)} if mp4 else None
    content.update(meta)
    if content.get("_media") in PAID and pics[0] and layouts.of(content, "instagram")["image"] != "none":
        result["cover_video"] = await _paid_cover(content, pillar, pics, out_dir)
    li = layouts.of(content, "linkedin") if "linkedin" in cfg.networks else None
    if li:
        if li["format"] != "text":
            li_piece = li_piece or await write_linkedin(content, li, li_feedback)
            content["_linkedin"] = li_piece
            photo = pics[0]
            if li["image"] == "photo" and not photo:
                (photo, _), _ = await photos.for_layout(content, li, out_dir)
            result["linkedin"] = await renderer.render_linkedin(li_piece, li, photo if li["image"] == "photo" else None,
                                                                out_dir / "linkedin")
        else:
            result["linkedin"] = {"format": "text", "layout": li["id"], "images": [], "pdf": None}
    content["_render"] = result
    content["_pillar"] = pillar
    return db.add_post(topic_id, content, str(out_dir), [str(p) for p in pics if p], version)


async def _paid_cover(content: dict, pillar: str, pics, out_dir: Path) -> dict | None:
    """Capa animada: vídeo do Runway ou do Higgsfield a partir da foto da capa + camada de texto da capa por cima.
    O vídeo cru fica ao lado da foto e é reaproveitado nas versões que mantêm a foto."""
    media = content["_media"]
    gen = PAID[media]
    rw = content.setdefault(f"_{media}", {gen.SPENT: 0})
    raw = pics[0].with_name(f"{pics[0].stem}-{media}.mp4")
    try:
        if not raw.exists():
            _, cr = await gen.video_from(pics[0], raw)
            rw[gen.SPENT] = rw.get(gen.SPENT, 0) + cr
        layer = await renderer.render_cover_layer(content, pillar, pics, out_dir / "cover-layer.png")
        mp4 = await runway.compose(raw, layer, out_dir / "feed" / "carrossel-01.mp4")
        return {"index": 0, "mp4": str(mp4)}
    except Exception as ex:  # gerador, render ou ffmpeg: a capa animada é extra
        log.warning("%s falhou na capa animada, capa sai como imagem: %s", gen.NAME, ex)
        rw["error"] = str(ex)
        return None


def _li_problems(piece: dict) -> list[str]:
    texts = [("headline", piece["headline"]), ("subhead", piece["subhead"]), ("closing", piece["closing"])]
    texts += [(f"página {i}", f"{pg['title']} {pg['text']}") for i, pg in enumerate(piece["pages"], 1)]
    found = []
    for where, text in texts:
        found += [f"- {where}: {label}" for rx, label in CHECKS if rx.search(text)]
        found += [f"- {where}: palavra a evitar '{w}'" for w in _banned(text)]
    return found


async def write_linkedin(content: dict, layout: dict, feedback: str | None = None) -> dict:
    """Peça própria do LinkedIn a partir do post (mesmo tema e fatos, outra forma). Guarda de linguagem: 1 rodada."""
    post = clean(content)
    current = content.get("_linkedin") if feedback else None
    if current:
        feedback = f"{feedback}\n\nPeça atual (JSON), mude só o que a orientação pede:\n{json.dumps(current, ensure_ascii=False)}"
    base = prompts.LINKEDIN.format(
        format=prompts.LINKEDIN_FORMATS[layout["format"]] + prompts.LINKEDIN_CHART[bool(layout.get("chart"))],
        post=json.dumps({"slides": post["slides"], "caption_linkedin": post["caption_linkedin"]}, ensure_ascii=False),
        feedback=f"\n# Orientação do humano (obrigatória)\n{feedback}\n" if feedback else "")
    piece = (await llm.structured(prompts.base_instructions(), base, LinkedInPiece)).model_dump()
    if probs := _li_problems(piece):
        piece = (await llm.structured(prompts.base_instructions(), base + "\n# Corrija também\n" + "\n".join(probs),
                                      LinkedInPiece)).model_dump()
    if layout["format"] == "single":
        piece["pages"] = piece["pages"][:1]
    return piece


async def _new_version(post_id: int, change, tag: str) -> int:
    """Nova versão do post com o mesmo texto (troca de layout ou de foto): só re-renderiza."""
    old = db.post(post_id)
    c = {k: v for k, v in old["content"].items() if k != "_render"}
    keep = await change(c, Path(old["render_dir"]))
    if keep is False:
        return post_id
    new_id = await _save(old["topic_id"], c.get("_pillar") or db.topic(old["topic_id"])["payload"]["pillar"], c,
                         old["version"] + 1, photos=keep, tag=tag)
    db.update_post(post_id, status="superseded")
    return new_id


def next_layout(c: dict) -> dict | None:
    """Layout do Instagram para onde o botão Trocar layout leva."""
    return layouts.get("instagram", layouts.following("instagram", layouts.of(c, "instagram")["id"]))


async def switch_layout(post_id: int, media: str | None = None) -> int:
    """Botão Trocar layout: próximo layout do rodízio do Instagram, sem reescrever o texto.
    media="free": tira o post do gerador pago, para a troca não gastar créditos."""
    async def change(c, _):
        cur = layouts.of(c, "instagram")["id"]
        nxt = layouts.following("instagram", cur)
        if not nxt or nxt == cur:
            return False
        c["_layout"] = {**(c.get("_layout") or {}), "instagram": nxt}
        if media:
            c["_media"] = media
        c.pop("_layout_note", None)
        c.pop("_photo", None)
        return None  # o novo layout busca as fotos dele
    return await _new_version(post_id, change, "layout")


async def own_photo(post_id: int, path: Path) -> int | None:
    """Foto enviada pelo humano na capa. Layout sem foto: vai o próximo do rodízio que usa. None = nenhum usa."""
    old = db.post(post_id)
    lay = layouts.of(old["content"], "instagram")["id"]
    if layouts.get("instagram", lay)["image"] == "none":
        lay = layouts.without_photo("instagram", lay, photo=True)
        if not lay:
            return None
    cta = old["photos"][1] if len(old["photos"]) > 1 else str(path)

    async def change(c, _):
        c["_layout"] = {**(c.get("_layout") or {}), "instagram": lay}
        c["_media"] = "free"  # a foto enviada não vai para o gerador pago (não anima nem gasta créditos)
        c.pop("_layout_note", None)
        info = c.get("_photo") or {}
        mine = {"slot": "capa", "source": "Telegram", "author": "enviada por você", "author_url": "", "page_url": ""}
        c["_photo"] = {**info, "credits": [mine] + [x for x in info.get("credits", []) if x["slot"] != "capa"]}
        return [str(path), cta]
    return await _new_version(post_id, change, "foto")


async def other_photo(post_id: int) -> int | None:
    """Botão Outra foto: próxima candidata já coletada para a capa (sem nova busca). None = não há outra."""
    old = db.post(post_id)
    nxt = await photos.next_cover(old["content"], Path(old["render_dir"]))
    if not nxt:
        return None
    path, info = nxt
    cta = old["photos"][1] if len(old["photos"]) > 1 else str(path)

    async def change(c, _):
        c["_photo"] = info
        return [str(path), cta]
    return await _new_version(post_id, change, "foto")
