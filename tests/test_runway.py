"""Testa o conector Runway sem chamar APIs (Runway, Buffer e modelo de texto simulados; render, camada da
capa e ffmpeg são reais). Uso: python -m tests.test_runway"""
import asyncio
import json
import os
import shutil
import subprocess
from io import BytesIO
from pathlib import Path

os.environ.update(BRAND="exemplo", OPENAI_API_KEY="test", RUNWAY_API_KEY="test", REVIEWER="off", VIDEO_MODE="off",
                  ANTHROPIC_API_KEY="", PEXELS_API_KEY="", DATA_DIR="/tmp/social-media-agent-test-runway",
                  ARCHIVE_DIR="/tmp/social-media-agent-test-runway/_social")
shutil.rmtree("/tmp/social-media-agent-test-runway", ignore_errors=True)

import httpx  # noqa: E402
from PIL import Image  # noqa: E402

from agent import content, costs, db, llm, publisher, runway, video  # noqa: E402
from agent.config import brand  # noqa: E402
from agent.models import EditorialReview, PostContent, TopicProposal  # noqa: E402

brand["instagram"] = {"rotation": ["tipografico", "foto-cheia", "split"]}  # o 1º do rodízio não tem foto
runway.POLL_S = 0
here = Path(__file__).parent
sample = json.loads((here / "sample_post.json").read_text())
sample.pop("pillar")
sample.pop("_nota", None)
TOPIC = TopicProposal(
    title="Tema", headline="Título", why_now="Teste.", angle="Novidade", practical_uses=["Uso 1", "Uso 2"],
    narrative="Gancho.", data_points=[{"fact": "Dado", "source_url": "https://example.com"}], synopsis="Teste.",
    outline=["capa", "cta"], pillar="Pilar 2", scores={"momentum": 8, "novelty": 9, "relevance": 9, "ownability": 9},
    sources=[{"name": "Exemplo", "url": "https://example.com", "date": None}]).model_dump()


async def fake_structured(instructions, prompt, schema, **kw):
    if schema is EditorialReview:
        return EditorialReview(scores=[{"criterion": "Capa", "score": 9, "note": "ok"}], issues=[], approved=True,
                               content=PostContent(**sample))
    return schema(**sample)


async def fake_image(prompt, out_path, **kw):
    out_path.write_bytes((here / "fixtures" / "diagram.png").read_bytes())


def jpeg(w, h) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (w, h), (70, 110, 100)).save(buf, "JPEG")
    return buf.getvalue()


MP4 = Path("/tmp/social-media-agent-test-runway/clip.mp4")
MP4.parent.mkdir(parents=True, exist_ok=True)
subprocess.run([video._ffmpeg(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=832x1104:rate=24",
                "-t", "2", "-pix_fmt", "yuv420p", str(MP4)], check=True)

RW = {"calls": [], "fail": None}
CREDITS = {"text_to_image": 8, "image_upscale": 2, "image_to_video": 25}
BUFFER: list[dict] = []


def handler(req: httpx.Request):
    if req.url.host == "api.dev.runwayml.com":
        assert req.headers["X-Runway-Version"] == runway.VERSION and req.headers["Authorization"] == "Bearer test"
        path = req.url.path.removeprefix("/v1/")
        if req.method == "POST":
            body = json.loads(req.content)
            RW["calls"].append((path, body))
            if RW["fail"] == path:
                return httpx.Response(400, json={"error": "You do not have enough credits"})
            return httpx.Response(200, json={"id": f"{path}-{len(RW['calls'])}", "estimatedCost": {"credits": CREDITS[path]}})
        kind = path.split("/")[1].rsplit("-", 1)[0]  # tasks/<kind>-<n>
        ext = "mp4" if kind == "image_to_video" else "png"
        return httpx.Response(200, json={"status": "SUCCEEDED", "output": [f"https://out.runway.test/{kind}.{ext}"]})
    if req.url.host == "out.runway.test":
        if req.url.path.endswith(".mp4"):
            return httpx.Response(200, content=MP4.read_bytes())
        return httpx.Response(200, content=jpeg(2160, 2880) if "upscale" in req.url.path else jpeg(1080, 1440))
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


async def create(media: str) -> dict:
    meter = costs.Meter()
    costs.current.set(meter)
    tid = db.add_topic(None, TOPIC, "approved", "request", "b-test", "teste")
    p = db.post(await content.create(tid, media))
    p["_meter"] = meter.as_dict()
    return p


async def main():
    db.init()
    llm.structured, llm.generate_image = fake_structured, fake_image
    real = httpx.AsyncClient
    httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler), **kw)

    # Free: nenhuma chamada ao Runway, mesmo com a chave configurada
    p0 = await create("free")
    assert RW["calls"] == [] and p0["content"]["_layout"]["instagram"] == "tipografico"
    assert "cover_video" not in p0["content"]["_render"]
    print("free ok: nenhuma chamada ao Runway")

    # Runway: o layout da vez (tipográfico) não usa foto, então vai o próximo com foto; fotos geradas + upscale e capa animada
    p1 = await create("runway")
    c = p1["content"]
    assert c["_layout"]["instagram"] == "foto-cheia", c["_layout"]
    assert [Path(x).name for x in p1["photos"]] == ["runway-cover.png", "runway-cta.png"], p1["photos"]
    assert Image.open(p1["photos"][0]).size == (2160, 2880), "foto ampliada 2× para o render"
    paths = [x[0] for x in RW["calls"]]
    assert paths == ["text_to_image", "image_upscale", "text_to_image", "image_upscale", "image_to_video"], paths
    i2v = RW["calls"][-1][1]
    assert i2v["ratio"] == "832:1104" and i2v["promptImage"].startswith("data:image/jpeg;base64,")
    assert "team meeting modern office" in RW["calls"][0][1]["promptText"]
    cv = c["_render"]["cover_video"]
    probe = subprocess.run([video._ffmpeg(), "-i", cv["mp4"]], capture_output=True, text=True).stderr
    assert cv["index"] == 0 and "1080x1350" in probe and "h264" in probe, probe[-400:]
    assert c["_runway"]["credits"] == 45 and abs(p1["_meter"]["agents"]["runway"] - 0.45) < 1e-9, (c["_runway"], p1["_meter"])
    print("runway ok: fotos geradas 2160×2880, capa animada H.264 1080×1350, 45 créditos (US$ 0,45 no custo)")

    # Nova versão que mantém a foto reaproveita o vídeo cru (sem gastar crédito de novo)
    n = len(RW["calls"])
    p1b = db.post(await content.revise(p1["id"], "Deixa o título da capa mais curto"))
    assert len(RW["calls"]) == n and p1b["content"]["_render"].get("cover_video"), "vídeo reaproveitado"
    print("ajuste ok: capa animada refeita com o mesmo vídeo, sem nova chamada ao Runway")

    # Publicação: capa animada entra como vídeo no carrossel do Instagram
    for k, v in {"publisher": "buffer", "buffer_api_key": "bk", "supabase_url": "https://x.supabase.co",
                 "supabase_key": "k", "story_frames": 1}.items():
        object.__setattr__(publisher.cfg, k, v)
    db.update_post(p1b["id"], status="approved")
    await publisher.publish(p1b["id"], publisher.next_slot())
    ig = next(x for x in BUFFER if x["channelId"] == "ig1")
    assert ig["assets"][0]["video"]["url"].endswith("carrossel-01.mp4") and "image" in ig["assets"][1], ig["assets"][:2]
    print("publicação ok: capa animada como vídeo no carrossel")

    # Sem crédito no Runway: o post sai no free, com aviso
    RW["fail"] = "text_to_image"
    p2 = await create("runway")
    c2 = p2["content"]
    assert "enough credits" in c2["_runway"]["error"] and "cover_video" not in c2["_render"], c2.get("_runway")
    assert len(c2["_render"]["feed"]) == 9
    print("sem crédito ok: post criado no free, com o erro do Runway para a prévia")

    httpx.AsyncClient = real


asyncio.run(main())
