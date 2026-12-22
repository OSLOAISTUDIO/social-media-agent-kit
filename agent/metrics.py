"""Resultado dos posts publicados (métricas do Buffer), para orientar a pesquisa dos próximos temas.

O Buffer atualiza as métricas uma vez por dia; o agente guarda as dos posts recentes também uma vez por dia.
A nota compara cada post com a média da própria marca em cada rede: 1,0 = média, 2,0 = o dobro.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx

from . import db, layouts
from .config import cfg
from .publisher import NEWEST, _gql, _labels, buffer_channels

# Peso de cada reação: salvar, compartilhar e comentar valem mais do que curtir
WEIGHTS = {"reactions": 1, "comments": 2, "shares": 3, "reposts": 3, "saves": 3}
MATURE = timedelta(days=3)  # antes disso o post ainda está ganhando alcance
MIN_POSTS = 4               # com menos, a comparação não diz nada
PAGES = 5

METRICS_Q = """query($i: PostsInput!, $a: String) { posts(first: 100, after: $a, input: $i) {
  edges { node { id metrics { type value unit } } } pageInfo { endCursor hasNextPage } } }"""


async def sync() -> int:
    """Guarda as métricas atuais dos últimos posts publicados. Devolve quantos posts têm números."""
    if cfg.publisher != "buffer" or not cfg.buffer_api_key:
        return 0
    wanted: dict[str, tuple[int, str]] = {}
    for r in db.rows("SELECT id, metricool FROM posts WHERE status = 'published' ORDER BY id DESC LIMIT 30"):
        for x in _labels(json.loads(r["metricool"] or "{}")):
            if x.get("id") and x["label"] in ("Instagram feed", "LinkedIn"):
                wanted[x["id"]] = (r["id"], x["label"].split()[0])
    if not wanted:
        return 0
    found: dict[int, dict] = {}
    async with httpx.AsyncClient(timeout=60, headers={"Authorization": f"Bearer {cfg.buffer_api_key}"}) as bf:
        ch = await buffer_channels(bf)
        channels = [ch[n] for n in ("instagram", "linkedin") if n in ch]
        orgs = (await _gql(bf, "{ account { organizations { id } } }"))["account"]["organizations"]
        for org in orgs:
            after = None
            for _ in range(PAGES):  # os stories também contam na lista: um post ocupa até 12 lugares
                d = (await _gql(bf, METRICS_Q, {"a": after, "i": {
                    "organizationId": org["id"], "filter": {"channelIds": channels}, "sort": NEWEST}}))["posts"]
                for edge in d["edges"]:
                    node = edge["node"]
                    if node["id"] in wanted and node.get("metrics"):
                        pid, net = wanted[node["id"]]
                        found.setdefault(pid, {})[net] = {m["type"]: m["value"] for m in node["metrics"]}
                page = d.get("pageInfo") or {}
                after = page.get("endCursor")
                if not page.get("hasNextPage") or not after:
                    break
    for pid, data in found.items():
        db.save_metrics(pid, data)
    return len(found)


def ranking() -> list[dict]:
    """Posts com métricas maduras, do melhor para o pior: {title, angle, pillar, layout, score, numbers}."""
    out = []
    limit = datetime.now(timezone.utc) - MATURE
    for r in db.rows("SELECT p.id, p.content, p.metricool, m.data, t.payload FROM metrics m JOIN posts p ON p.id = m.post_id "
                     "JOIN topics t ON t.id = p.topic_id ORDER BY p.id DESC LIMIT 30"):
        when = json.loads(r["metricool"] or "{}").get("when")
        if not when or datetime.fromisoformat(when) > limit:
            continue
        topic, nets = json.loads(r["payload"]), json.loads(r["data"])
        lay = layouts.of(json.loads(r["content"]), "instagram")
        out.append({"id": r["id"], "title": topic["title"], "angle": topic.get("angle", ""),
                    "pillar": topic.get("pillar", ""), "layout": lay["name"] if lay else "", "numbers": nets,
                    "raw": {n: sum(v.get(k, 0) * w for k, w in WEIGHTS.items()) for n, v in nets.items()}})
    mean = {}
    for net in {n for x in out for n in x["raw"]}:
        vals = [x["raw"][net] for x in out if net in x["raw"]]
        mean[net] = sum(vals) / len(vals)
    for x in out:
        rel = [v / mean[n] for n, v in x["raw"].items() if mean[n]]
        x["score"] = round(sum(rel) / len(rel), 2) if rel else 0.0
    return sorted(out, key=lambda x: x["score"], reverse=True) if any(mean.values()) else []


def note() -> str:
    """Bloco para o prompt da pesquisa; vazio enquanto há poucos posts medidos."""
    rk = ranking()
    if len(rk) < MIN_POSTS:
        return ""
    k = min(3, len(rk) // 2)

    def line(x: dict) -> str:
        return (f"- {x['title']} (tipo {x['angle'] or 'n/d'}, pilar {x['pillar']}): "
                f"{x['score']:.1f}× a média de engajamento da marca")
    return ("\nO que funcionou com o público desta marca (engajamento real dos posts publicados):\n"
            + "\n".join(map(line, rk[:k])) + "\nO que funcionou menos:\n" + "\n".join(map(line, rk[-k:]))
            + "\nUse como pista do tipo de assunto e de gancho que rende, sem repetir os temas e sem deixar de "
              "propor novidade: são poucos posts, não uma regra.\n")
