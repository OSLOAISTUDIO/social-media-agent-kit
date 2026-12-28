"""Conector Runway (opcional, pago): fotos de capa e CTA geradas e capa animada em vídeo.

Com RUNWAY_API_KEY, o bot pergunta a cada tema aprovado se o post sai com Runway ou com o caminho
free (fotos do Pexels/biblioteca e o Agent Vídeo). No Runway:
  image()  text_to_image (gen4_image, 3:4) + upscale 2× (magnific), para o render em 2×
  video()  image_to_video a partir da foto da capa (movimento sutil de câmera), 5 s
  cover()  junta o vídeo com a camada de texto da capa (PNG transparente) em MP4 1080 × 1350
Qualquer falha (sem crédito, recusa, tempo esgotado) levanta RunwayError: o post segue no free.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import subprocess
from io import BytesIO
from pathlib import Path

import httpx

from . import costs, video
from .config import brand, cfg

log = logging.getLogger(__name__)

API = "https://api.dev.runwayml.com/v1"
VERSION = "2024-11-06"
USD_PER_CREDIT = 0.01
NAME, SPENT = "Runway", "credits"  # SPENT: unidade do gasto guardado em content["_runway"]
POLL_S = 5  # a API não atualiza uma tarefa mais rápido que isso
VIDEO_PROMPT = ("Subtle cinematic camera motion, slow push-in, natural ambient movement, realistic, "
                "no text, no logos, no cuts, no people appearing.")


class RunwayError(RuntimeError):
    """Runway não entregou (sem crédito, recusa de moderação, erro ou tempo esgotado)."""


def enabled() -> bool:
    return bool(cfg.runway_api_key)


def spent(amount: float) -> str:
    return f"{amount} créditos"


def _headers() -> dict:
    return {"Authorization": f"Bearer {cfg.runway_api_key}", "X-Runway-Version": VERSION}


async def _run(path: str, body: dict, timeout_s: int = 600) -> tuple[list[str], int]:
    """Cria a tarefa e espera terminar. Devolve (URLs de saída, créditos)."""
    async with httpx.AsyncClient(timeout=60, headers=_headers()) as http:
        try:
            r = await http.post(f"{API}/{path}", json=body)
        except httpx.HTTPError as ex:
            raise RunwayError(f"{path}: sem conexão ({ex or type(ex).__name__})") from ex
        if r.status_code >= 400:
            raise RunwayError(f"{path}: {r.status_code} {r.text[:300]}")
        task = r.json()
        credits = int((task.get("estimatedCost") or {}).get("credits") or 0)
        try:
            for _ in range(timeout_s // 5):
                await asyncio.sleep(POLL_S)
                try:
                    t = (await http.get(f"{API}/tasks/{task['id']}")).json()
                except (httpx.HTTPError, ValueError) as ex:  # oscilação: a tarefa (já paga) segue rodando
                    log.warning("consulta da tarefa do Runway falhou, tentando de novo: %s", ex)
                    continue
                status = t.get("status")
                if status == "SUCCEEDED":
                    costs.record_usd("runway", credits * USD_PER_CREDIT)
                    return t.get("output") or [], credits
                if status in ("FAILED", "CANCELLED"):
                    raise RunwayError(f"{path}: {t.get('failure') or t.get('failureCode') or status}")
        except asyncio.CancelledError:  # o humano parou o post
            try:
                await http.delete(f"{API}/tasks/{task['id']}")
            except httpx.HTTPError as ex:
                log.warning("cancelamento no Runway falhou: %s", ex)
            raise
        raise RunwayError(f"{path}: tempo esgotado ({timeout_s}s)")


async def _download(url: str, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=180, follow_redirects=True) as http:
        try:
            r = await http.get(url)
            r.raise_for_status()
        except httpx.HTTPError as ex:
            raise RunwayError(f"download falhou ({ex or type(ex).__name__})") from ex
        out.write_bytes(r.content)
    return out


def jpeg(path: Path, width: int = 1080) -> bytes:
    """Imagem reduzida em JPEG (a API do Runway aceita até 5 MB)."""
    from PIL import Image

    img = Image.open(path).convert("RGB")
    if img.width > width:
        img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
    buf = BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _data_uri(path: Path) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(jpeg(path)).decode()


def image_prompt(content: dict, variation: str) -> str:
    scene = "; ".join(content.get("photo_queries") or [])
    return (f"Editorial photograph. {brand['visual'].get('photo_mood', '')}. Mood: {content.get('photo_mood', '')}. "
            f"Scene: {scene}. {variation}. Natural light, calm area for a headline, no text, no logos, "
            f"no watermarks.")[:1000]


async def image(content: dict, out: Path, variation: str = "Opening shot") -> tuple[Path, int]:
    """Foto gerada (3:4) e ampliada 2× para ficar na resolução do render. Devolve (arquivo, créditos)."""
    urls, cr = await _run("text_to_image", {"model": cfg.runway_image_model, "ratio": "1080:1440",
                                            "promptText": image_prompt(content, variation)})
    if not urls:
        raise RunwayError("text_to_image sem imagem na saída")
    raw = await _download(urls[0], out.with_name(out.stem + "-raw.png"))
    try:
        up, cr2 = await _run("image_upscale", {"model": "magnific_precision_upscaler_v2", "imageUri": _data_uri(raw),
                                               "scaleFactor": 2, "flavor": "photo"})
        if not up:
            raise RunwayError("image_upscale sem imagem na saída")
        return await _download(up[0], out), cr + cr2
    except RunwayError as ex:  # sem upscale a foto ainda serve (fica menos nítida no 2×)
        log.warning("upscale do Runway falhou, segue com a foto original: %s", ex)
        raw.rename(out)
        return out, cr


async def video_from(photo: Path, out: Path, seconds: int = 5) -> tuple[Path, int]:
    urls, cr = await _run("image_to_video", {"model": cfg.runway_video_model, "promptImage": _data_uri(photo),
                                             "promptText": VIDEO_PROMPT, "ratio": "832:1104", "duration": seconds},
                          timeout_s=900)
    if not urls:
        raise RunwayError("image_to_video sem vídeo na saída")
    return await _download(urls[0], out), cr


async def compose(raw_video: Path, layer: Path, out: Path) -> Path:
    """Vídeo do Runway por baixo, camada de texto da capa (PNG transparente) por cima, em 1080 × 1350."""
    ff = video._ffmpeg()
    if not ff:
        raise RunwayError("ffmpeg não encontrado")
    cmd = [ff, "-y", "-loglevel", "error", "-i", str(raw_video), "-i", str(layer), "-filter_complex",
           "[0:v]scale=1080:1350:force_original_aspect_ratio=increase,crop=1080:1350,setsar=1[v];"
           "[v][1:v]overlay=0:0,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
           "-an", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
           "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
           "-movflags", "+faststart", str(out)]
    proc = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not out.exists():
        raise RunwayError(f"ffmpeg: {proc.stderr[-300:]}")
    return out
