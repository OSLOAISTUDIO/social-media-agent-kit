"""Renderiza tests/sample_post.json sem chamar nenhuma API.
Uso: python -m tests.render_sample [--all-layouts] [--photo caminho.jpg]
  --all-layouts  um render por layout do Instagram (e do LinkedIn, se a marca tiver) para conferir as capas
  --photo        foto para capa e CTA (sem ela, usa as fotos da marca ou fundo sólido)"""
import asyncio
import json
import sys
from pathlib import Path

from agent import layouts
from agent.config import BRAND_SLUG, cfg
from agent.render.renderer import pick_photos, render, render_linkedin

here = Path(__file__).parent


async def main():
    sample = here / f"sample_post_{BRAND_SLUG}.json"
    content = json.loads((sample if sample.exists() else here / "sample_post.json").read_text())
    # Diagrama de exemplo no lugar do que o gpt-image-2 geraria.
    # Ilustração da marca (tests/fixtures/diagram_<slug>.png), se houver; senão, a genérica
    fixture = here / "fixtures" / f"diagram_{BRAND_SLUG}.png"
    if not fixture.exists():
        fixture = here / "fixtures" / "diagram.png"
    content["_images"] = {str(i): str(fixture)
                          for i, s in enumerate(content["slides"]) if s["layout"] == "illustration"}
    photos = (Path(sys.argv[sys.argv.index("--photo") + 1]),) * 2 if "--photo" in sys.argv else pick_photos([])
    out = cfg.runs_dir / "_sample"
    if "--all-layouts" not in sys.argv:
        res = await render(content, content["pillar"], photos, out)
        print("feed:", len(res["feed"]), "stories:", len(res["story"]), "overflow:", res["overflow"])
        print(out)
        return
    for lid, lay in layouts.catalog("instagram").items():
        pics = photos if lay["image"] == "photo" else (None, None)
        res = await render({**content, "_layout": {"instagram": lid}}, content["pillar"], pics, out / f"instagram-{lid}")
        print(f"instagram {lid}: capa {res['feed'][0]} · stories {res['story'][0]} · overflow {res['overflow']}")
    if layouts.enabled("linkedin") or "--linkedin" in sys.argv:
        piece = json.loads((here / "sample_linkedin.json").read_text())
        for lid, lay in layouts.catalog("linkedin").items():
            if lay["format"] == "text":
                continue
            res = await render_linkedin(piece, lay, photos[0] if lay["image"] == "photo" else None,
                                        out / f"linkedin-{lid}")
            print(f"linkedin {lid} ({lay['format']}): {res['images'][0]} · {len(res['images'])} peça(s)")


asyncio.run(main())
