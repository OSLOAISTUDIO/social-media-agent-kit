"""Testa layouts em rodízio, busca de fotos (Pexels simulado), escolha por visão (Claude simulado) e a peça
própria do LinkedIn, sem chamar APIs. Uso: python -m tests.test_layouts"""
import asyncio
import json
import os
import shutil
from io import BytesIO
from pathlib import Path

os.environ.update(BRAND="exemplo", OPENAI_API_KEY="test", ANTHROPIC_API_KEY="test", PEXELS_API_KEY="test", REVIEWER="off",
                  VIDEO_MODE="off", DATA_DIR="/tmp/social-media-agent-test-layouts",
                  ARCHIVE_DIR="/tmp/social-media-agent-test-layouts/_social")
shutil.rmtree("/tmp/social-media-agent-test-layouts", ignore_errors=True)

import httpx  # noqa: E402
from PIL import Image  # noqa: E402

from agent import claude, content, db, layouts, llm, photos, publisher  # noqa: E402
from agent.config import brand  # noqa: E402
from agent.render import renderer  # noqa: E402
from agent.models import EditorialReview, LinkedInPiece, PostContent, TopicProposal  # noqa: E402

# Marca com 3 layouts no Instagram e documento próprio no LinkedIn
brand["instagram"] = {"rotation": ["foto-cheia", "tipografico", "split"]}
brand["linkedin"] = {"rotation": ["documento"]}

here = Path(__file__).parent
sample = json.loads((here / "sample_post.json").read_text())
sample.pop("pillar")
sample.pop("_nota", None)
li_sample = json.loads((here / "sample_linkedin.json").read_text())
TOPIC = TopicProposal(
    title="Tema de exemplo", headline="Título", why_now="Teste.", angle="Novidade",
    practical_uses=["Uso 1", "Uso 2"], narrative="Gancho direto.",
    data_points=[{"fact": "Dado de teste", "source_url": "https://example.com"}], synopsis="Teste.",
    outline=["capa", "cta"], pillar="Pilar 2", scores={"momentum": 8, "novelty": 9, "relevance": 9, "ownability": 9},
    sources=[{"name": "Exemplo", "url": "https://example.com", "date": None}]).model_dump()

TEXT_CALLS: list[tuple[str, str]] = []  # (esquema, prompt) das chamadas ao modelo de texto


async def fake_structured(instructions, prompt, schema, **kw):
    TEXT_CALLS.append((schema.__name__, prompt))
    if schema is EditorialReview:
        return EditorialReview(scores=[{"criterion": "Capa", "score": 9, "note": "ok"}], issues=[], approved=True,
                               content=PostContent(**sample))
    if schema is LinkedInPiece:
        return LinkedInPiece(**li_sample)
    assert schema is PostContent, schema
    return PostContent(**sample)


async def fake_image(prompt, out_path, **kw):
    out_path.write_bytes((here / "fixtures" / "diagram.png").read_bytes())


RANKS: list[int] = []  # quantas fotos o Claude viu em cada escolha


async def fake_claude(system, blocks, schema, *, model, agent, **kw):
    assert schema is photos.PhotoRank and agent == "photos", (schema, agent)
    n = sum(1 for b in blocks if b["type"] == "image")
    RANKS.append(n)
    return schema(ranking=list(range(n, 0, -1)), reason="a última combina mais")  # ordem invertida


def jpeg(w=200, h=300) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (w, h), (90, 120, 110)).save(buf, "JPEG")
    return buf.getvalue()


PEX = {"ids": [1, 2, 3, 4, 5], "searches": [], "small": 99}
BUFFER: list[dict] = []


def handler(req: httpx.Request):
    if req.url.host == "api.pexels.com":
        PEX["searches"].append(dict(req.url.params))
        big = [{"id": i, "width": 3000, "height": 4500 if req.url.params["orientation"] == "portrait" else 2000,
                "url": f"https://www.pexels.com/photo/{i}/", "photographer": f"Autor {i}",
                "photographer_url": f"https://www.pexels.com/@a{i}", "alt": "foto",
                "src": {"original": f"https://images.pexels.com/photos/{i}/o.jpeg",
                        "medium": f"https://images.pexels.com/photos/{i}/m.jpeg"}} for i in PEX["ids"]]
        small = {**big[0], "id": PEX["small"], "width": 800, "height": 1200} if big else None
        return httpx.Response(200, json={"photos": ([small] if small else []) + big})
    if req.url.host == "images.pexels.com":
        return httpx.Response(200, content=jpeg())
    if "/storage/v1/object/" in req.url.path:
        return httpx.Response(200, json={"Key": "ok"})
    if req.url.host == "api.buffer.com":
        q = json.loads(req.content)["query"]
        if "organizations" in q:
            return httpx.Response(200, json={"data": {"account": {"organizations": [{"id": "org1", "name": "x"}]}}})
        if "channels" in q:
            return httpx.Response(200, json={"data": {"channels": [
                {"id": "ig1", "service": "instagram", "name": "x", "isLocked": False, "isDisconnected": False},
                {"id": "li1", "service": "linkedin", "name": "x", "isLocked": False, "isDisconnected": False}]}})
        if "posts(" in q:
            return httpx.Response(200, json={"data": {"posts": {"edges": []}}})
        BUFFER.append(json.loads(req.content)["variables"]["input"])
        return httpx.Response(200, json={"data": {"createPost": {"post": {"id": f"p{len(BUFFER)}", "dueAt": "x"}}}})
    raise AssertionError(f"chamada inesperada: {req.url}")


async def new_post() -> dict:
    tid = db.add_topic(None, TOPIC, "approved", "request", "b-test", "teste")
    return db.post(await content.create(tid))


def lay(p: dict) -> str:
    return p["content"]["_layout"]["instagram"]


LABELS = ".micro, .eyebrow, .kicker, .tag"


async def test_no_microlabels():
    """Post antigo (com eyebrow, tag e kicker) e layout de marca com .micro: nada disso aparece nas peças."""
    from playwright.async_api import async_playwright

    old = json.loads((here / "sample_post.json").read_text())
    assert old["slides"][0]["tag"] and old["slides"][1]["eyebrow"] and li_sample["kicker"], "a amostra é de post antigo"
    out = Path("/tmp/social-media-agent-test-layouts/labels")
    out.mkdir(parents=True, exist_ok=True)
    pages = {f"ig-{lid}-{story}": renderer.build_html({**old, "_layout": {"instagram": lid}}, "Pilar 2", (None, None), story)
             for lid in layouts.catalog("instagram") for story in (False, True)}
    for lid, lay_ in layouts.catalog("linkedin").items():
        if lay_["format"] != "text":
            await renderer.render_linkedin(li_sample, lay_, None, out / lid)
            pages[f"li-{lid}"] = (out / lid / "linkedin.html").read_text()
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        for name, html in pages.items():
            extra = '<div class="foot"><span class="src"></span><span class="micro">RÓTULO DA MARCA</span></div><p class="kicker">X</p>'
            await page.set_content(html.replace('<div class="pad', extra + '<div class="pad'))
            assert await page.locator(LABELS).count(), "o layout da marca trouxe rótulos"
            seen = await page.evaluate("s => [...document.querySelectorAll(s)].filter(x => x.offsetParent).length", LABELS)
            text = (await page.evaluate("document.body.innerText")).lower()
            assert not seen and "rótulo da marca" not in text, (name, seen)
            for gone in ("em alta", "arraste", "toque para", "/ 09", "obrigado por ler", "insights", "menos adoção"):
                assert gone not in text, (name, gone)
        await browser.close()
    print(f"microlabels ok: nenhum em {len(pages)} conjuntos de peças, nem em post antigo ou layout da marca")


async def main():
    db.init()
    await test_no_microlabels()
    llm.structured, llm.generate_image, claude.structured = fake_structured, fake_image, fake_claude
    real = httpx.AsyncClient
    httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler), **kw)

    # 1º post: layout A (foto cheia), foto do Pexels escolhida por visão, sem a de baixa resolução
    p1 = await new_post()
    c1 = p1["content"]
    assert lay(p1) == "foto-cheia" and c1["_layout"]["linkedin"] == "documento", c1["_layout"]
    assert [Path(x).stem for x in p1["photos"]] == ["pexels-5", "pexels-4"], p1["photos"]
    assert RANKS == [5] and all(s["orientation"] == "portrait" for s in PEX["searches"]), (RANKS, PEX["searches"])
    assert {s["query"] for s in PEX["searches"]} == set(sample["photo_queries"]), PEX["searches"]
    assert [x["key"] for x in c1["_photo"]["pool"]] == ["pexels-3", "pexels-2", "pexels-1"]
    assert "Autor 5" in photos.credit_line(c1["_photo"])
    capa = next(x for x in TEXT_CALLS if x[0] == "PostContent")[1]
    assert "foto cheia" in capa, "quem escreve sabe o layout da capa"
    li = c1["_render"]["linkedin"]
    assert li["format"] == "document" and Path(li["pdf"]).exists() and len(li["images"]) == 5, li
    print("layout A ok: foto cheia com foto do Pexels (2160+ px, escolhida por visão), peça própria do LinkedIn")

    # Outra foto: próxima candidata, sem nova busca e sem custo de texto
    calls, searches = len(TEXT_CALLS), len(PEX["searches"])
    p1b = db.post(await content.other_photo(p1["id"]))
    assert [Path(x).stem for x in p1b["photos"]] == ["pexels-3", "pexels-4"], p1b["photos"]
    assert len(TEXT_CALLS) == calls and len(PEX["searches"]) == searches, "Outra foto não chama modelo nem busca"
    assert db.post(p1["id"])["status"] == "superseded" and p1b["version"] == p1["version"] + 1
    assert p1b["content"]["_linkedin"] == c1["_linkedin"], "a peça do LinkedIn não é reescrita"
    print("outra foto ok: pexels-3 na capa, sem chamada de texto nem busca nova")

    # 2º post: layout B (tipográfico) nunca busca foto
    searches = len(PEX["searches"])
    p2 = await new_post()
    assert lay(p2) == "tipografico" and p2["photos"] == [] and len(PEX["searches"]) == searches
    print("layout B ok: tipográfico, sem busca de foto")

    # Versão descartada/substituída não conta no rodízio
    db.update_post(p2["id"], status="superseded")
    assert layouts.assign()["instagram"] == "tipografico", layouts.assign()
    db.update_post(p2["id"], status="review")
    assert layouts.assign()["instagram"] == "split"
    print("rodízio ok: post substituído não consome a vez")

    # 3º post: layout C (split) pede foto horizontal e não repete as usadas recentemente
    p3 = await new_post()
    assert lay(p3) == "split" and PEX["searches"][-1]["orientation"] == "landscape"
    assert [Path(x).stem for x in p3["photos"]] == ["pexels-2", "pexels-1"], p3["photos"]
    print("layout C ok: foto e texto, fotos não repetidas")

    # 4º post: volta para A, mas nenhuma foto nova serve → sai no próximo layout sem foto e a prévia avisa
    assert layouts.assign()["instagram"] == "foto-cheia"
    p4 = await new_post()
    assert lay(p4) == "tipografico" and p4["photos"] == [] and "Nenhuma foto boa" in p4["content"]["_layout_note"]
    assert layouts.assign()["instagram"] == "split", "o rodízio segue do layout realmente usado"
    print("sem foto boa ok: caiu para o tipográfico com aviso; rodízio segue do layout usado")

    # Trocar layout: só re-renderiza (sem chamada de texto)
    PEX["ids"] = [21, 22]
    calls = len(TEXT_CALLS)
    p4b = db.post(await content.switch_layout(p4["id"]))
    assert lay(p4b) == "split" and [Path(x).stem for x in p4b["photos"]] == ["pexels-22", "pexels-21"], p4b["photos"]
    assert len(TEXT_CALLS) == calls and "_layout_note" not in p4b["content"]
    print("trocar layout ok: tipográfico → split, sem custo de texto")

    # Ajuste só no LinkedIn: carrossel, fotos e legendas ficam; só a peça do LinkedIn é refeita
    calls = len(TEXT_CALLS)
    p5 = db.post(await content.revise(p4b["id"], "No LinkedIn, deixa o fechamento mais direto"))
    new_calls = TEXT_CALLS[calls:]
    assert [x[0] for x in new_calls] == ["LinkedInPiece"] and "mais direto" in new_calls[0][1], new_calls
    assert p5["photos"] == p4b["photos"] and p5["content"]["slides"] == p4b["content"]["slides"]
    assert lay(p5) == "split"
    print("ajuste só no LinkedIn ok: 1 chamada (peça do LinkedIn), resto mantido")

    # Publicação: o LinkedIn recebe o documento próprio, não o carrossel do Instagram
    for k, v in {"publisher": "buffer", "buffer_api_key": "bk", "supabase_url": "https://x.supabase.co",
                 "supabase_key": "k", "story_frames": 2}.items():
        object.__setattr__(publisher.cfg, k, v)
    db.update_post(p5["id"], status="approved")
    await publisher.publish(p5["id"], publisher.next_slot())
    li_post = next(x for x in BUFFER if x["channelId"] == "li1")
    doc = li_post["assets"][0]["document"]
    assert doc["url"].endswith("/linkedin/linkedin.pdf") and "/linkedin/" in doc["thumbnailUrl"], doc
    assert doc["title"] == li_sample["headline"].replace("\n", " "), doc
    ig = next(x for x in BUFFER if x["channelId"] == "ig1")
    assert all("/feed/" in a["image"]["url"] for a in ig["assets"])
    print("publicação ok: LinkedIn com documento próprio, Instagram com o carrossel")

    # LinkedIn em infográfico: capa com gráfico + páginas de detalhe no PDF; quem escreve recebe a regra do gráfico
    brand["linkedin"] = {"rotation": ["infografico-doc"]}
    calls = len(TEXT_CALLS)
    p6 = await new_post()
    li = p6["content"]["_render"]["linkedin"]
    assert li["layout"] == "infografico-doc" and li["format"] == "document" and len(li["images"]) == 5, li
    li_prompt = next(x[1] for x in TEXT_CALLS[calls:] if x[0] == "LinkedInPiece")
    assert "infográfico" in li_prompt and "chart" in li_prompt
    print("LinkedIn infográfico ok: capa com gráfico + 3 páginas + fechamento no PDF")

    httpx.AsyncClient = real


def test_setup_layouts():
    """scripts.setup_layouts só troca rotation/source e cria a seção quando falta (sem perder o resto)."""
    import tomllib

    from scripts.setup_layouts import set_key
    base = '[visual]\nink = "#000"\n\n[instagram]\nrotation = ["padrao"]\n\n[[instagram.layouts]]\nid = "x"\nimage = "none"\n'
    out = set_key(base, "instagram", "rotation", '["x", "split"]')
    out = set_key(out, "linkedin", "rotation", '["infografico"]')
    out = set_key(out, "photos", "source", '"library"')
    t = tomllib.loads(out)
    assert t["instagram"]["rotation"] == ["x", "split"] and t["instagram"]["layouts"][0]["id"] == "x", t
    assert t["linkedin"]["rotation"] == ["infografico"] and t["photos"]["source"] == "library" and t["visual"]["ink"] == "#000"
    print("setup de layouts ok: rotation trocada, layouts da marca preservados, seções novas criadas")


asyncio.run(main())
test_setup_layouts()
