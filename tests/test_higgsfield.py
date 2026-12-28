"""Testa o conector Higgsfield sem chamar a API (Higgsfield e modelo de texto simulados; render, camada da capa e
ffmpeg são reais). Uso: python -m tests.test_higgsfield"""
import asyncio
import json
import os
import shutil
import subprocess
from io import BytesIO
from pathlib import Path

DATA = "/tmp/social-media-agent-test-higgsfield"
os.environ.update(BRAND="exemplo", OPENAI_API_KEY="test", HIGGSFIELD_API_KEY="id:segredo", RUNWAY_API_KEY="",
                  REVIEWER="off", VIDEO_MODE="off", ANTHROPIC_API_KEY="", PEXELS_API_KEY="", DATA_DIR=DATA,
                  ARCHIVE_DIR=f"{DATA}/_social")
shutil.rmtree(DATA, ignore_errors=True)

import httpx  # noqa: E402
from PIL import Image  # noqa: E402

from agent import content, costs, db, higgsfield, llm, video  # noqa: E402
from agent.config import brand, cfg  # noqa: E402
from agent.models import EditorialReview, PostContent, TopicProposal  # noqa: E402

brand["instagram"] = {"rotation": ["tipografico", "foto-cheia"]}  # o 1º do rodízio não tem foto
higgsfield.POLL_S = 0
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


MP4 = Path(DATA) / "clip.mp4"
MP4.parent.mkdir(parents=True, exist_ok=True)
subprocess.run([video._ffmpeg(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=834x1112:rate=24",
                "-t", "2", "-pix_fmt", "yuv420p", str(MP4)], check=True)
USD = {cfg.higgsfield_image_model: "0.10", cfg.higgsfield_video_model: "0.50"}
HF = {"calls": [], "keys": [], "fail": None, "flaky": 0, "status": "completed", "canceled": []}


def handler(req: httpx.Request):
    path = req.url.path.strip("/")
    if req.url.host == "upload.test":
        assert "authorization" not in req.headers, "a credencial não vai para o storage"
        return httpx.Response(200)
    if req.url.host == "out.test":
        if path.endswith(".mp4"):
            return httpx.Response(200, content=MP4.read_bytes())
        buf = BytesIO()
        Image.new("RGB", (1536, 2048), (70, 110, 100)).save(buf, "PNG")
        return httpx.Response(200, content=buf.getvalue())
    assert req.url.host == "api.higgsfield.ai" and req.headers["authorization"] == "Key id:segredo", req.url
    if path == "files/generate-upload-url":
        return httpx.Response(200, json={"public_url": "https://cdn.test/capa.jpg", "upload_url": "https://upload.test/x",
                                         "upload_headers": {"x-storage": "1"}})
    if path.startswith("estimate/"):
        return httpx.Response(200, json={"usd": USD[path.removeprefix("estimate/")]})
    if path.endswith("/cancel"):
        HF["canceled"].append(path)
        return httpx.Response(202)
    if path.startswith("requests/"):
        if HF["status"] != "completed":
            return httpx.Response(200, json={"status": HF["status"]})
        out = {"video": {"url": "https://out.test/v.mp4"}} if "video" in path else {"images": [{"url": "https://out.test/i.png"}]}
        return httpx.Response(200, json={"status": "completed", **out})
    HF["keys"].append(req.headers["idempotency-key"])
    if HF["flaky"]:
        HF["flaky"] -= 1
        return httpx.Response(503)
    if HF["fail"] == path:
        return httpx.Response(402, json={"detail": "not enough credits"})
    HF["calls"].append((path, json.loads(req.content)))
    return httpx.Response(200, json={"request_id": "video-1" if "video" in path else "img-1", "status": "queued"})


async def create() -> dict:
    meter = costs.Meter()
    costs.current.set(meter)
    p = db.post(await content.create(db.add_topic(None, TOPIC, "approved", "request", "b", "teste"), "higgsfield"))
    p["_meter"] = meter.as_dict()
    return p


async def main():
    db.init()
    llm.structured, llm.generate_image = fake_structured, fake_image
    real = httpx.AsyncClient
    httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler), **kw)

    HF["flaky"] = 1  # um 503 no primeiro envio: repete com a mesma chave de idempotência
    p = await create()
    c = p["content"]
    assert HF["keys"][0] == HF["keys"][1] and len(set(HF["keys"])) == 3, HF["keys"]
    assert [x[0] for x in HF["calls"]] == [cfg.higgsfield_image_model] * 2 + [cfg.higgsfield_video_model], HF["calls"]
    assert HF["calls"][-1][1]["image_url"] == "https://cdn.test/capa.jpg"
    assert c["_layout"]["instagram"] == "foto-cheia", "layout sem foto dá lugar ao próximo com foto"
    assert [Path(x).name for x in p["photos"]] == ["higgsfield-cover.png", "higgsfield-cta.png"], p["photos"]
    probe = subprocess.run([video._ffmpeg(), "-i", c["_render"]["cover_video"]["mp4"]], capture_output=True, text=True).stderr
    assert "1080x1350" in probe and "h264" in probe, probe[-400:]
    assert abs(c["_higgsfield"]["usd"] - 0.70) < 1e-9 and abs(p["_meter"]["agents"]["higgsfield"] - 0.70) < 1e-9
    print("higgsfield ok: fotos, capa animada 1080×1350, US$ 0,70 no custo, envio repetido sem duplicar")

    n = len(HF["calls"])
    p2 = db.post(await content.revise(p["id"], "Deixa o título da capa mais curto"))
    assert len(HF["calls"]) == n and p2["content"]["_render"].get("cover_video"), "vídeo reaproveitado"
    print("ajuste ok: mesma capa animada, sem nova geração")

    HF["fail"] = cfg.higgsfield_image_model
    p3 = await create()
    assert "not enough credits" in p3["content"]["_higgsfield"]["error"] and len(p3["content"]["_render"]["feed"]) == 9
    HF["fail"] = None
    print("sem saldo ok: post criado no free, com o erro para a prévia")

    HF["status"] = "in_progress"  # o humano para o post no meio da geração
    higgsfield.POLL_S = 0.01
    task = asyncio.create_task(higgsfield.image(sample, Path(DATA) / "x.png"))
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and HF["canceled"] == ["requests/img-1/cancel"], HF["canceled"]
    print("cancelar ok: o pedido também é cancelado no Higgsfield")
    httpx.AsyncClient = real


asyncio.run(main())
