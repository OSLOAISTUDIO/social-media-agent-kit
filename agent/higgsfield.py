"""Conector Higgsfield (opcional, pago): a mesma entrega do Runway (fotos de capa e CTA e capa animada), com os
modelos da conta Higgsfield da empresa.

Com HIGGSFIELD_API_KEY ("id-da-chave:segredo", de console.higgsfield.ai), o bot oferece [Gerar com Higgsfield] a
cada tema aprovado. O gasto vem em dólar, da estimativa da própria API, e só conta quando a geração termina.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path

import httpx

from . import costs, runway
from .config import cfg

log = logging.getLogger(__name__)

API = "https://api.higgsfield.ai"
NAME, SPENT = "Higgsfield", "usd"  # SPENT: unidade do gasto guardado em content["_higgsfield"]
POLL_S = 5


class HiggsfieldError(runway.RunwayError):
    """Higgsfield não entregou. Herda do erro do Runway: quem segue no free quando um falha segue com o outro."""


def enabled() -> bool:
    return bool(cfg.higgsfield_api_key)


def spent(amount: float) -> str:
    return costs.usd(amount)


def headers() -> dict:
    return {"Authorization": f"Key {cfg.higgsfield_api_key}"}


async def estimate(http: httpx.AsyncClient, model: str, body: dict) -> float:
    try:
        r = await http.post(f"{API}/estimate/{model}", json=body)
        r.raise_for_status()
        return float(r.json()["usd"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as ex:  # sem estimativa, a geração segue
        log.warning("estimativa do Higgsfield falhou (%s): o custo deste item não entra na conta", ex)
        return 0.0


async def _submit(http: httpx.AsyncClient, model: str, body: dict) -> dict:
    """Envia o pedido. A chave de idempotência deixa repetir depois de uma falha sem gerar (e cobrar) duas vezes."""
    key = {"Idempotency-Key": str(uuid.uuid4())}
    for attempt in range(3):
        try:
            r = await http.post(f"{API}/{model}", json=body, headers=key)
        except httpx.HTTPError as ex:
            err = f"{model}: sem conexão ({ex or type(ex).__name__})"
        else:
            if r.status_code < 400:
                return r.json()
            err = f"{model}: {r.status_code} {r.text[:300]}"
            if r.status_code != 429 and r.status_code < 500:  # chave, saldo ou parâmetro: repetir não adianta
                break
        if attempt < 2:
            await asyncio.sleep(POLL_S * (attempt + 1))
    raise HiggsfieldError(err)


async def _run(model: str, body: dict, timeout_s: int = 600) -> tuple[dict, float]:
    """Gera e espera terminar. Devolve (resposta final, US$)."""
    async with httpx.AsyncClient(timeout=60, headers=headers()) as http:
        usd = await estimate(http, model, body)
        url = f"{API}/requests/{(await _submit(http, model, body))['request_id']}"
        try:
            for _ in range(timeout_s // 5):
                await asyncio.sleep(POLL_S)
                try:
                    r = await http.get(f"{url}/status")
                    r.raise_for_status()
                    res = r.json()
                except (httpx.HTTPError, ValueError) as ex:  # oscilação: o pedido segue rodando lá
                    log.warning("consulta do Higgsfield falhou, tentando de novo: %s", ex)
                    continue
                if res["status"] == "completed":
                    costs.record_usd("higgsfield", usd)
                    return res, usd
                if res["status"] in ("failed", "nsfw", "canceled"):  # a API não cobra nenhum dos três
                    raise HiggsfieldError(f"{model}: {res.get('error') or res['status']}")
        except asyncio.CancelledError:  # o humano parou o post: na fila, o cancelamento devolve o valor
            try:
                await http.post(f"{url}/cancel")
            except httpx.HTTPError as ex:
                log.warning("cancelamento no Higgsfield falhou: %s", ex)
            raise
        raise HiggsfieldError(f"{model}: tempo esgotado ({timeout_s}s)")


async def _upload(photo: Path) -> str:
    """Sobe a foto da capa para o Higgsfield animar. Devolve a URL pública dela."""
    data = await asyncio.to_thread(runway.jpeg, photo)
    try:
        async with httpx.AsyncClient(timeout=60, headers=headers()) as http:
            r = await http.post(f"{API}/files/generate-upload-url", json={"content_type": "image/jpeg"})
            r.raise_for_status()
            up = r.json()
        async with httpx.AsyncClient(timeout=180) as http:  # sem a credencial: a URL é do storage
            (await http.put(up["upload_url"], content=data, headers=up["upload_headers"])).raise_for_status()
        return up["public_url"]
    except (httpx.HTTPError, ValueError, KeyError) as ex:
        raise HiggsfieldError(f"envio da foto falhou ({ex or type(ex).__name__})") from ex


async def image(content: dict, out: Path, variation: str = "Opening shot") -> tuple[Path, float]:
    res, usd = await _run(cfg.higgsfield_image_model, {
        "prompt": runway.image_prompt(content, variation), "aspect_ratio": "3:4", "resolution": "1080p"})
    if not res.get("images"):
        raise HiggsfieldError("geração sem imagem na saída")
    return await runway._download(res["images"][0]["url"], out), usd


async def video_from(photo: Path, out: Path, seconds: int = 5) -> tuple[Path, float]:
    res, usd = await _run(cfg.higgsfield_video_model, {
        "prompt": runway.VIDEO_PROMPT, "image_url": await _upload(photo), "duration": seconds, "resolution": "1080p"},
        timeout_s=900)
    if not res.get("video"):
        raise HiggsfieldError("geração sem vídeo na saída")
    return await runway._download(res["video"]["url"], out), usd
