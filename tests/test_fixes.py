"""Falhas no meio do caminho (publicação parcial, clique duplo, retomadas) e recursos da 1.5: versão nova, semana,
limpeza, resultados, cancelar, Runway, voz e foto. Sem chamar APIs nem renderizar. Uso: python -m tests.test_fixes"""
import asyncio
import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

DATA = "/tmp/social-media-agent-test-fixes"
shutil.rmtree(DATA, ignore_errors=True)
os.environ.update(OPENAI_API_KEY="t", ANTHROPIC_API_KEY="", RUNWAY_API_KEY="", PEXELS_API_KEY="k", PUBLISHER="buffer",
                  BUFFER_API_KEY="b", BUFFER_QUEUE_LIMIT="10", STORY_FRAMES="0", PUBLISH_NETWORKS="instagram,linkedin",
                  SUPABASE_URL="https://x.co", SUPABASE_SERVICE_KEY="k", TELEGRAM_ALLOWED_CHAT_IDS="1", TELEGRAM_BOT_TOKEN="1:t",
                  POST_SLOTS="TUE 10:00,THU 10:00", DATA_DIR=DATA, ARCHIVE_DIR=f"{DATA}/_social")

import httpx  # noqa: E402

from agent import bot, cleanup, content, costs, db, layouts, llm, metrics, photos, publisher, research, reviewer, runway, updates, video, xarm  # noqa: E402
from agent.config import brand  # noqa: E402
from agent.models import LinkedInPiece, PostContent  # noqa: E402

here = Path(__file__).parent
sample = json.loads((here / "sample_post.json").read_text())
for k in ("pillar", "_nota"):
    sample.pop(k, None)
li_sample = json.loads((here / "sample_linkedin.json").read_text())
brand["instagram"] = {"rotation": ["foto-cheia", "tipografico"]}
brand["linkedin"] = {"rotation": ["documento"]}
db.init()

REAL = httpx.AsyncClient
CREATED: list[dict] = []  # publicações pedidas ao Buffer
FAIL: set[int] = set()    # quais (1 = primeira) respondem 429
QUERIES: list[dict] = []


def buffer_api(req: httpx.Request) -> httpx.Response:
    if "/storage/" in req.url.path:
        return httpx.Response(200, json={})
    body = json.loads(req.content)
    q, v = body["query"], body["variables"]
    if "organizations" in q:
        return httpx.Response(200, json={"data": {"account": {"organizations": [{"id": "o"}]}}})
    if "channels(" in q:
        return httpx.Response(200, json={"data": {"channels": [
            {"id": x, "service": x, "name": x, "isLocked": False, "isDisconnected": False}
            for x in ("instagram", "linkedin", "twitter")]}})
    if "posts(" in q:
        QUERIES.append(v["i"])
        return httpx.Response(200, json={"data": {"posts": {"edges": []}}})
    CREATED.append(v["input"])
    if len(CREATED) in FAIL:
        return httpx.Response(429)
    return httpx.Response(200, json={"data": {"createPost": {"post": {"id": f"p{len(CREATED)}", "dueAt": "x"}}}})


def mock(handler):
    httpx.AsyncClient = lambda **k: REAL(transport=httpx.MockTransport(handler), **k)


def new_post(status="approved", stories=3, li=None) -> int:
    tid = db.add_topic(None, {"title": "T", "pillar": "P"}, "approved")
    d = Path(DATA) / "runs" / f"t{tid}"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "a.png"
    shutil.copy(here / "fixtures" / "diagram.png", f)
    c = {**sample, "_layout": {"instagram": "tipografico", "linkedin": "documento"},
         "_render": {"feed": [str(f)] * stories, "story": [str(f)] * stories, "overflow": [], "pdf": None,
                     "linkedin": li or {"format": "text", "layout": "texto", "images": [], "pdf": None}}}
    pid = db.add_post(tid, c, str(d), [])
    db.update_post(pid, status=status)
    return pid


SENT: list[tuple[str, object]] = []


def context():
    async def send(chat, text, reply_markup=None, **k):
        SENT.append((text, reply_markup))
    tasks: list[asyncio.Task] = []
    jobs: list = []

    def create_task(c):
        tasks.append(asyncio.ensure_future(c))
        return tasks[-1]
    app = NS(create_task=create_task,
             job_queue=NS(run_once=lambda fn, when, data, name: jobs.append((name, when))))
    return NS(bot=NS(send_message=send), application=app, tasks=tasks, jobs=jobs, args=[])


async def press(ctx, data: str, markup="BOTOES"):
    """Clique em um botão do Telegram."""
    async def ok(*a, **k):
        pass
    q = NS(data=data, answer=ok, edit_message_reply_markup=ok, message=NS(reply_markup=markup))
    await bot.on_button(NS(callback_query=q, effective_chat=NS(id=1), message=None), ctx)


async def drain(ctx):
    while ctx.tasks:
        await ctx.tasks.pop(0)


async def test_partial_publish():
    mock(buffer_api)
    pid = new_post()
    CREATED.clear(), FAIL.update({1})
    try:
        await publisher.publish(pid, publisher.next_slot())
        raise AssertionError("nada foi criado: a falha precisa subir")
    except RuntimeError:
        assert db.post(pid)["status"] == "approved"
    CREATED.clear(), FAIL.clear(), FAIL.add(3)  # a 2ª story falha depois do carrossel criado
    when = publisher.next_slot()
    ctx = context()
    SENT.clear()
    await bot.do_publish(ctx, 1, pid, "at", when)
    p = db.post(pid)
    assert p["status"] == "published" and len(CREATED) == 5, "o resto segue e o post não pode ser refeito inteiro"
    assert "Story 2" in SENT[-1][0] and SENT[-1][1].inline_keyboard[0][0].callback_data == f"rp:{pid}"
    res = {r["label"]: r["status"] for r in await publisher.verify(pid)}
    assert res["Story 2"] == "error" and res["Instagram feed"] != "error"
    assert QUERIES[-1]["sort"][0]["direction"] == "desc", "sem ordem, canal com mais de 100 posts não acha os novos"
    CREATED.clear(), FAIL.clear()
    await bot.retry_publish(ctx, 1, pid)
    assert len(CREATED) == 1 and CREATED[0]["mode"] == "customScheduled", "ainda no futuro: mantém o horário"
    assert CREATED[0]["dueAt"][:16] == (when + timedelta(minutes=2)).astimezone(publisher.timezone.utc).strftime("%Y-%m-%dT%H:%M")
    assert ctx.jobs[-1][1] > when, "só confere depois do horário agendado"
    # LinkedIn com peça própria: a nova tentativa leva a peça dele, não o carrossel do Instagram
    CREATED.clear()
    await publisher.retry_failed(pid, ["LinkedIn"])
    assert CREATED[0]["channelId"] == "linkedin" and CREATED[0]["assets"] == []
    # vaga ocupada não é oferecida de novo
    assert publisher.next_slot() != when and publisher.next_slot(taken=set()) == when
    # nunca cabe na fila: explica em vez de sugerir outro horário
    try:
        await publisher.publish(new_post(stories=10), when)
        raise AssertionError("11 publicações não cabem em 10")
    except publisher.QueueFull as ex:
        assert "STORY_FRAMES" in str(ex)
    # disco cheio na cópia de arquivo não vira erro de publicação
    real, publisher.archive = publisher.archive, lambda _: (_ for _ in ()).throw(OSError("disco cheio"))
    pid = new_post()
    await publisher.publish(pid, publisher.next_slot())
    publisher.archive = real
    assert db.post(pid)["status"] == "published"
    print("publicação ok: falha parcial registrada, nova tentativa no horário, vaga livre, fila impossível")


async def test_buttons():
    ctx = context()
    # publicado ou versão antiga: nenhum botão muda o post
    pid = new_post("published")
    await press(ctx, f"ok:{pid}")
    assert db.post(pid)["status"] == "published"
    old = new_post("superseded")
    db.add_post(db.post(old)["topic_id"], db.post(old)["content"], "", [], 2)
    await press(ctx, f"ok:{old}")
    assert db.post(old)["status"] == "superseded" and "versão antiga" in SENT[-1][0]
    # dois cliques em publicar: uma publicação só
    pid, calls, gate = new_post(), [], asyncio.Event()

    async def slow(*a, **k):
        calls.append(a)
        await gate.wait()
        raise RuntimeError("caiu <b>")
    real, bot.do_publish = bot.do_publish, slow
    await press(ctx, f"pub:{pid}:now")
    await asyncio.sleep(0)
    await press(ctx, f"pub:{pid}:now")
    gate.set()
    SENT.clear()
    await drain(ctx)
    bot.do_publish = real
    assert len(calls) == 1 and not bot.BUSY
    assert SENT[-1][1] == "BOTOES" and "&lt;b&gt;" in SENT[-1][0], "o erro devolve os botões"
    # tweet já enviado não volta para aprovado
    tid = db.add_tweet(xarm.week_key(), "oi", {})
    db.update_tweet(tid, status="published", buffer={"when": datetime.now(bot.TZ).isoformat(), "posts": []})
    await press(ctx, f"tw:{tid}:ok")
    assert db.tweet(tid)["status"] == "published"
    # depois de um deploy, a conferência do tweet é retomada
    jq = context()
    await bot.reschedule_checks(NS(job_queue=jq.application.job_queue))
    assert f"tw-{tid}" in [n for n, _ in jq.jobs]
    print("botões ok: sem publicação dupla, versão antiga bloqueada, erro devolve os botões")


async def test_messages():
    ctx = context()
    SENT.clear()
    link = "https://news.google.com/" + "a" * 400
    await bot.say(ctx, 1, "\n".join(f'• {i} (<a href="{link}">fonte</a>)' for i in range(30)), "KB")
    assert len(SENT) > 1 and all(t.count("<a ") == t.count("</a>") and len(t) <= 4096 for t, _ in SENT)
    assert [k for _, k in SENT] == [None] * (len(SENT) - 1) + ["KB"]
    assert "".join(bot.chunks("<b>" + "x" * 9000 + "</b>")).replace("\n", "") == "x" * 9000
    httpx.AsyncClient = REAL
    jobs = bot.build_app().job_queue
    jobs.scheduler.start(paused=True)
    assert all(j.misfire_grace_time is None for j in jobs.scheduler.get_jobs()), "atraso de 1 s não pula a segunda"
    jobs.scheduler.shutdown()
    # /pendentes mostra também tema sem resposta e tweet
    db.execute("DELETE FROM posts"), db.execute("DELETE FROM topics"), db.execute("DELETE FROM tweets")
    t = db.add_topic(None, {"title": "Tema parado", "pillar": "P"}, "approved")
    tw = db.add_tweet(xarm.week_key(), "Tweet parado", {})
    real, bot.topic_text = bot.topic_text, lambda x, label: f"{label} {x['title']}"
    SENT.clear()
    await bot.cmd_pendentes(NS(effective_chat=NS(id=1)), ctx)
    bot.topic_text = real
    cbs = [k.inline_keyboard[0][0].callback_data for _, k in SENT]
    assert cbs == [f"ap:{t}", f"tw:{tw}:ok"], cbs
    print("mensagens ok: texto longo dividido sem quebrar links, agenda tolera atraso, /pendentes completo")


async def test_content():
    asked: list[tuple[str, str]] = []

    async def fake(instructions, prompt, schema, **k):
        asked.append((schema.__name__, prompt))
        return schema(**(li_sample if schema is LinkedInPiece else sample))
    real_llm, llm.structured = llm.structured, fake
    used = []

    async def render(c, pillar, pics, out):
        used.append(layouts.of(c, "instagram")["id"])
        return {"feed": [], "story": [], "pdf": None, "overflow": ["slide-02"] if len(used) == 1 else []}
    real = content.renderer.render, content.renderer.render_linkedin, content.illustration.ensure

    async def same(c, cache):
        return c

    async def render_li(*a, **k):
        return {"format": "document", "layout": "documento", "images": [], "pdf": None, "overflow": []}
    content.renderer.render, content.renderer.render_linkedin, content.illustration.ensure = render, render_li, same
    pid = new_post("review")
    c = db.post(pid)["content"]
    nid = await content._save(db.post(pid)["topic_id"], "P", {**c, "slug": "Ação & Cia/2026 " + "x" * 90}, 2)
    assert used == ["tipografico"] * 2, f"encurtar o texto não troca o layout: {used}"
    n = db.post(nid)
    assert n["content"]["slug"].startswith("acao-cia-2026-x") and len(n["content"]["slug"]) <= 60
    assert n["content"]["slug"] in n["render_dir"]
    # ajuste só do LinkedIn recebe a peça atual
    asked.clear()
    assert content.linkedin_only("No LinkedIn, troque o título da capa") and not content.linkedin_only("troque a capa e o LinkedIn")
    await content.revise(nid, "No LinkedIn, troque o título da capa")
    assert [a for a, _ in asked] == ["LinkedInPiece"] and li_sample["headline"][:20] in asked[0][1]

    # ajuste que falha não some com o post
    async def boom(*a, **k):
        raise RuntimeError("fora do ar")
    llm.structured, pid = boom, new_post("review")
    try:
        await content.revise(pid, "mais curto")
        raise AssertionError
    except RuntimeError:
        assert db.post(pid)["status"] == "review"
    content.renderer.render, content.renderer.render_linkedin, content.illustration.ensure = real
    llm.structured = real_llm

    banned, content.BANNED[:] = content.BANNED[:], ["ia", "Sinergia"]
    assert content._banned("Um dia de sinergia") == ["Sinergia"] and content._banned("A IA chegou") == ["ia"]
    content.BANNED[:] = banned
    ten = {"slides": [{"layout": "cover"}] * 10}
    assert len(video.carry(ten, {"slides": [{"layout": "motion"}]})["slides"]) == 10, "carrossel do Instagram: até 10"
    print("criação ok: layout mantido, slug limpo, LinkedIn a partir da peça atual, falha não perde o post")


async def test_sources():
    async def bad(*a):
        raise TypeError("feed sem data")

    async def good(*a):
        return ["notícia"]
    real = research.references.collect, research._hacker_news, research._news, research.apify.collect
    research.references.collect, research._hacker_news, research._news, research.apify.collect = bad, good, good, good
    assert "notícia" in await research.collect_signals(), "uma fonte com defeito não derruba a pesquisa"
    research.references.collect, research._hacker_news, research._news, research.apify.collect = real
    # direcionar um pedido avulso mantém o pedido e não o transforma em "texto de referência"
    req = f"custos de nuvem{research.DIRECTION_MARK}{'fala com CFO ' * 30}"
    assert not research.is_reference(req) and research.is_reference("https://a.com/b" + research.DIRECTION_MARK + "x")

    # foto que não baixa: vai a próxima candidata
    cands = [{"key": f"k{i}", "source": "Pexels", "author": "", "author_url": "", "page_url": "",
              "download": f"https://p/{i}"} for i in range(4)]

    async def found(*a):
        return list(cands)

    async def ranked(c, *a):
        return c, ""
    photos.search, photos.rank = found, ranked
    photos.CONF["source"] = "search"
    mock(lambda r: httpx.Response(404 if r.url.path == "/0" else 200, content=b"jpg"))
    (cover, cta), info = await photos.for_layout(sample, {"image": "photo"}, Path(DATA) / "fotos")
    assert (cover.stem, cta.stem, len(info["pool"])) == ("k1", "k2", 1)
    mock(lambda r: httpx.Response(500))
    try:
        await runway._download("https://p/x", Path(DATA) / "o.png")
        raise AssertionError
    except runway.RunwayError:
        pass
    assert costs._price("claude-sonnet-9") == costs.PRICES["claude-sonnet-5-6"]
    object.__setattr__(reviewer.cfg, "reviewer_model", "claude-sonnet-5-6")
    assert reviewer.label() == "Revisor (Claude Sonnet 5.6)"

    # modelo que só pede ferramenta: a última rodada obriga a responder
    seen = []

    class Responses:
        async def parse(self, **k):
            seen.append(k.get("tool_choice"))
            done = k.get("tool_choice") == "none"
            call = NS(type="function_call", name="x", arguments="{}", call_id="1")
            return NS(id="r", usage=None, output=[] if done else [call], output_parsed="ok" if done else None, output_text="")
    llm._client = NS(responses=Responses())
    assert await llm.structured("", "", PostContent, brand_files=True, max_tool_rounds=3) == "ok" and len(seen) == 4
    llm._client = None
    print("fontes ok: sinais, fotos, Runway e ferramentas toleram falha")


async def test_updates():
    log = "# Versões\n\n## 9.1.0 · 2027\n\n**Novo.** Use `x`.\n\n## 1.0.0 · 2026\n\nVelho.\n"
    state = {"v": "9.1.0"}
    mock(lambda r: httpx.Response(200, text=state["v"] if r.url.path.endswith("VERSION") else log))
    ctx = context()
    SENT.clear()
    await bot.update_job(ctx)
    await bot.update_job(ctx)
    assert len(SENT) == 1 and "9.1.0" in SENT[0][0] and "Novo. Use x." in SENT[0][0] and "Velho" not in SENT[0][0]
    for v in (updates.INSTALLED, "0.9.9"):
        state["v"] = v
        assert await updates.newer() is None
    assert updates._key("1.10.0") > updates._key("1.9.9")
    print("versão nova ok: avisa uma vez, nunca para a mesma ou anterior")


def test_week():
    db.execute("DELETE FROM weeks")
    monday = datetime.fromisoformat(bot.week_start()).replace(tzinfo=bot.TZ)
    late = monday + timedelta(days=1)
    assert not bot.missed_week(late), "instalação nova não dispara a pergunta"
    db.get_or_create_week("2020-01-06")
    assert bot.missed_week(late) and not bot.missed_week(monday + timedelta(hours=8))
    w = db.get_or_create_week(bot.week_start())
    assert not bot.missed_week(late)
    # 5 posts na semana e 2 vagas na grade: entram mais 3 dias, na mesma hora
    assert publisher.week_slots(late) == ["TUE 10:00", "THU 10:00"]
    db.update_week(w["id"], n_posts=5)
    assert publisher.week_slots(late) == ["TUE 10:00", "THU 10:00", "MON 10:00", "WED 10:00", "FRI 10:00"]
    db.update_week(w["id"], n_posts=None)
    assert [research.candidates_for(n) for n in (1, 2, 3, 5)] == [4, 5, 6, 7]
    print("semana ok: pergunta perdida volta uma vez, até 5 posts com vagas extras")


async def test_cleanup():
    old = (datetime.now() - timedelta(days=100)).isoformat(timespec="seconds")
    future = (datetime.now(bot.TZ) + timedelta(days=5)).isoformat()

    def aged(status, when=old):
        pid = new_post(status)
        p = db.post(pid)
        d = db.cfg.runs_dir / f"{p['topic_id']:04d}-{p['content']['slug']}" / "v1"
        d.mkdir(parents=True)
        db.update_post(pid, created_at=old, published_at=old, metricool={"when": when, "posts": []}, render_dir=str(d))
        return pid, d
    (gone, d_gone), *kept = aged("published"), aged("review"), aged("approved"), aged("changes"), aged("published", future)
    slug = db.post(gone)["content"]["slug"]
    mine, retry = f"20260101-{gone:04d}-{slug}", f"202601011030-{gone:04d}-{slug}-retry"
    folders = [mine, retry, f"20260101-{kept[0][0]:04d}-{slug}", f"20260101-{gone:04d}-outra-marca", "fotos-do-site"]
    deleted: list[str] = []

    def storage(req):
        body = json.loads(req.content)
        if req.method == "DELETE":
            deleted.extend(body["prefixes"])
            return httpx.Response(200, json=[])
        names = {"": folders, mine: ["feed", "a.pdf"], f"{mine}/feed": ["1.jpg"], f"{retry}/storie": ["2.jpg"]}
        return httpx.Response(200, json=[{"name": n} for n in names.get(body["prefix"], [])])
    mock(storage)
    await cleanup.run()
    assert not d_gone.exists() and all(d.exists() for _, d in kept), "só sai o que terminou há mais de 90 dias"
    assert sorted(deleted) == sorted([f"{mine}/a.pdf", f"{mine}/feed/1.jpg", f"{retry}/storie/2.jpg"]), deleted
    db.execute("DELETE FROM posts")
    print("limpeza ok: pendente, agendado e pasta de outra marca ficam")


async def test_metrics():
    past = (datetime.now(bot.TZ) - timedelta(days=10)).isoformat()
    nodes = []
    for i, likes in enumerate((10, 50, 20, 0)):
        tid = db.add_topic(None, {"title": f"Tema {i}", "pillar": "P", "angle": "Novidade"}, "approved")
        pid = db.add_post(tid, {**sample, "_layout": {"instagram": "tipografico"}}, "", [])
        db.update_post(pid, status="published", metricool={"when": past, "posts": [{"id": f"m{i}", "label": "Instagram feed"},
                                                                                {"id": f"s{i}", "label": "Story 1"}]})
        nodes.append({"id": f"m{i}", "metrics": [{"type": "reactions", "value": likes, "unit": "count"}]})
    young = db.add_post(tid, dict(sample), "", [])
    db.update_post(young, status="published", metricool={"when": datetime.now(bot.TZ).isoformat(), "posts": [
        {"id": "novo", "label": "LinkedIn"}]})
    nodes.append({"id": "novo", "metrics": [{"type": "reactions", "value": 999, "unit": "count"}]})
    pages = [nodes[:2], nodes[2:]]

    def api(req):
        body = json.loads(req.content)
        if "metrics" not in body["query"]:
            return buffer_api(req)
        k = int(body["variables"]["a"] or 0)
        return httpx.Response(200, json={"data": {"posts": {"edges": [{"node": n} for n in pages[k]], "pageInfo": {
            "endCursor": str(k + 1), "hasNextPage": k == 0}}}})
    mock(api)
    assert await metrics.sync() == 5
    rk = metrics.ranking()
    assert [x["title"] for x in rk] == ["Tema 1", "Tema 2", "Tema 0", "Tema 3"] and rk[0]["score"] == 2.5, rk
    prompts_seen = []

    async def fake(instructions, prompt, schema, **k):
        prompts_seen.append(prompt)
        return schema(landscape="", candidates=[])
    real = llm.structured, research.collect_signals

    async def none():
        return ""
    llm.structured, research.collect_signals = fake, none
    await research.research()
    await research.research(request="custos de nuvem")
    llm.structured, research.collect_signals = real
    assert "Tema 1" in prompts_seen[0].split("O que funcionou com")[1] and "O que funcionou com" not in prompts_seen[1]
    ctx = context()
    SENT.clear()
    await bot.send_results(ctx, 1)
    assert "2,5×" in SENT[-1][0] and "50 curtidas" in SENT[-1][0]
    # calendário: agendado e vaga livre, em ordem
    slot = publisher.next_slot()
    db.update_post(young, metricool={"when": slot.isoformat(), "posts": []})
    SENT.clear()
    await bot.cmd_calendario(NS(effective_chat=NS(id=1)), ctx)
    lines = SENT[-1][0].split("\n")
    assert bot.fmt(slot) in lines[1] and "📌" in lines[1] and any("vaga livre" in x for x in lines[2:]), lines
    db.execute("DELETE FROM posts")
    print("resultados ok: páginas do Buffer, post novo fora da conta, pesquisa orientada, calendário")


async def test_cancel():
    ctx, gate, done = context(), asyncio.Event(), []

    async def slow(name):
        await gate.wait()
        done.append(name)
    bot.background(ctx, 1, slow("pesquisa"), "pesquisar temas", lock="topic:1")
    bot.background(ctx, 1, slow("publicação"), "publicar", lock="post:1", cancel=False)
    bot.background(ctx, 2, slow("outro chat"), "pesquisar temas")
    db.set_awaiting(1, "revision", 1)
    db.execute("DELETE FROM topics")
    db.execute("INSERT INTO topics (id, title, payload, status, created_at) VALUES (1, 'T', '{}', 'approved', '2026')")
    await asyncio.sleep(0)
    SENT.clear()
    await bot.cmd_cancelar(NS(effective_chat=NS(id=1)), ctx)
    gate.set()
    await drain(ctx)
    await asyncio.sleep(0)
    assert done == ["publicação", "outro chat"], done
    assert not bot.BUSY and not bot.RUNNING and db.awaiting(1)[0] is None
    # a tarefa era a criação de um post: uma mensagem do que parou e outra perguntando do rascunho
    assert len(SENT) == 2 and "segue até o fim" in SENT[0][0] and buttons(SENT[1]) == ["dk:1", "dx:1"], SENT
    assert db.get_setting("running") == "[]", "tarefa terminada ou cancelada não vira aviso"
    print("cancelar ok: para a tarefa e a pergunta, nunca a publicação nem outro chat")


def buttons(sent) -> list[str]:
    return [b.callback_data for row in sent[1].inline_keyboard for b in row]


def test_stop_words():
    for t in ("para", "Parar!", "pare", "para tudo", "pode parar", "cancela esse post", "cancelar", "interrompe a produção",
              "pausa por favor", "pausar", "não, para", "para de criar o post", "por favor, pare agora", "stop"):
        assert bot.STOP.fullmatch(t), t
    for t in ("para quinta às 18h", "não para", "para o LinkedIn, faz um texto", "post sobre pausa no trabalho",
              "para amanhã", "cancelamento de contratos com IA", "faz um post sobre parar de usar planilha"):
        assert not bot.STOP.fullmatch(t), t


async def test_stop_and_draft():
    """Parar por mensagem no meio da criação: pergunta, rascunho de 30 min que continua de onde parou, exclusão."""
    ctx, gate, wrote = context(), asyncio.Event(), []
    for t in ("posts", "topics", "drafts"):
        db.execute(f"DELETE FROM {t}")
    reserve = db.add_topic(None, {"title": "Reserva", "pillar": "P"}, "backlog", "request", "b1", "pedido")
    tid = db.add_topic(None, {"title": "Tema <x>", "pillar": "P"}, "approved", "request", "b1", "pedido")

    async def ask_(prompt, **k):
        wrote.append(prompt)
        costs.record_usd("openai", 0.10)
        return json.loads(json.dumps(sample))

    async def same(c, *a, **k):
        return c

    async def none(*a, **k):
        return None

    async def save(topic_id, pillar, c, version, photos=None, **k):
        await gate.wait()
        return db.add_post(topic_id, {**c, "_render": {}}, "", photos, version)

    async def reviewed(post_id, topic):
        return post_id
    previews = []

    async def preview(c, chat, post_id):
        previews.append(post_id)
    names = ("_ask", "_polish", "_editorial", "_with_video", "_save", "_review_post")
    real = [getattr(content, n) for n in names], bot.send_preview, reviewer.review_plan
    for n, f in zip(names, (ask_, same, same, same, save, reviewed)):
        setattr(content, n, f)
    bot.send_preview, reviewer.review_plan = preview, none

    async def start(data):
        await press(ctx, data)
        for _ in range(50):
            await asyncio.sleep(0)

    async def stop(text):
        SENT.clear()
        await bot.handle_text(ctx, 1, text)
        assert not bot.RUNNING and not bot.BUSY and buttons(SENT[-1]) == [f"dk:{tid}", f"dx:{tid}"], SENT
    await start(f"md:{tid}:free")
    assert bot.busy_in(1) and db.draft(tid)["content"]["slides"], "o texto pronto fica guardado antes do render"
    await stop("para tudo")
    assert abs(db.cost("draft", tid) - 0.10) < 1e-9, "o que já foi gasto entra na conta"
    # guarda por 30 minutos; reiniciar o bot não perde o prazo
    await press(ctx, f"dk:{tid}")
    left = datetime.fromisoformat(db.draft(tid)["expires_at"]) - datetime.now(bot.TZ)
    assert timedelta(minutes=29) < left <= timedelta(minutes=30) and ctx.jobs[-1][0] == f"draft-{tid}"
    boot = context()
    await bot.on_startup(NS(job_queue=boot.application.job_queue))
    assert f"draft-{tid}" in [n for n, _ in boot.jobs]
    # continuar: prazo sai, não escreve de novo, e parar outra vez também funciona
    await start(f"dc:{tid}")
    assert db.draft(tid)["expires_at"] is None and len(wrote) == 1
    await bot.draft_job(NS(bot=ctx.bot, job=NS(data=tid)))
    assert db.topic(tid)["status"] == "approved", "rascunho retomado não é apagado no fim do prazo"

    async def says_stop(*a, **k):
        return NS(kind="stop", brief="")
    ask_model, llm.structured = llm.structured, says_stop
    await stop("esquece, não quero mais")
    llm.structured = ask_model
    # reinício no meio também oferece continuar
    SENT.clear()
    await bot.interrupted_job(NS(bot=ctx.bot, job=NS(data=[[1, "criar o post", f"topic:{tid}"], [1, "publicar", "post:9"]])))
    assert buttons(SENT[0]) == [f"dc:{tid}", f"dk:{tid}", f"dx:{tid}"] and SENT[1][1] is None and "confira a rede" in SENT[1][0]
    gate.set()
    await start(f"dc:{tid}")
    await drain(ctx)
    pid = previews[-1]
    assert len(wrote) == 1 and db.post(pid)["content"]["slides"] and not db.draft(tid), "retomou do texto pronto"
    # excluir: nada do conteúdo sobra, o número não é reaproveitado e botão antigo não age em outro post
    runs = bot.cfg.runs_dir / f"{tid:04d}-tema"
    runs.mkdir(parents=True, exist_ok=True)
    db.save_draft(tid, chat_id=1, expires_at=(datetime.now(bot.TZ) - timedelta(minutes=1)).isoformat())
    await bot.draft_job(NS(bot=ctx.bot, job=NS(data=tid)))
    assert not runs.exists() and not db.draft(tid) and "apagado" in SENT[-1][0]
    for t in (tid, reserve):
        assert (db.topic(t)["status"], db.topic(t)["title"], db.topic(t)["payload"]) == ("deleted", "", {}), "tema e reservas"
    assert db.post(pid)["content"] == {} and "Tema" not in json.dumps(db.recent_titles())
    assert db.add_topic(None, {"title": "Outro", "pillar": "P"}, "proposed") not in (tid, reserve)
    for data in (f"ok:{pid}", f"dc:{tid}", f"ap:{tid}"):
        await press(ctx, data)
        assert SENT[-1][0] in (bot.GONE, "Esse tema já virou post (ou está virando). Use /pendentes para ver a prévia."), SENT[-1]
    # post aprovado nunca é excluído
    ok = new_post("approved")
    assert not await bot.purge(db.post(ok)["topic_id"]) and db.post(ok)["content"]["slides"]
    SENT.clear()
    text, bot.topic_text = bot.topic_text, lambda x, label: x["title"]
    await bot.cmd_pendentes(NS(effective_chat=NS(id=1)), ctx)
    bot.topic_text = text
    assert [t for t, _ in SENT if t in ("", "Outro")] == ["Outro"], "excluído não volta em /pendentes"
    for i, n in enumerate(names):
        setattr(content, n, real[0][i])
    bot.send_preview, reviewer.review_plan = real[1:]
    db.execute("DELETE FROM posts")
    print("parar ok: para por mensagem, guarda 30 min, continua sem reescrever e exclui do banco sem deixar conteúdo")


async def test_no_timeouts():
    """Rede ruim ou etapa longa: o clique vale, o álbum chega foto a foto e a tarefa longa avisa que está viva."""
    ctx, log_ = context(), []
    pid = new_post("review", stories=2)

    async def late(*a, **k):
        raise bot.BadRequest("Query is too old and response timeout expired")

    async def offline(*a, **k):
        raise bot.TimedOut()
    q = NS(data=f"when:{pid}", answer=late, edit_message_reply_markup=offline, message=NS(reply_markup=None))
    SENT.clear()
    await bot.on_button(NS(callback_query=q, effective_chat=NS(id=1), message=None), ctx)
    assert SENT, "clique antigo ou rede ruim não perde o pedido"
    sleep = asyncio.sleep

    async def fast(s):
        await sleep(0)
    bot.asyncio.sleep = fast

    async def group(chat, media):
        log_.append("álbum")
        raise bot.TimedOut()

    async def photo(chat, data, caption=None):
        assert len(data) < 500_000
        log_.append(caption)

    async def edit(text, chat, mid):
        log_.append(text)

    async def delete(chat, mid):
        log_.append("apagou")

    async def first(chat, text, **k):
        log_.append(text)
        return NS(message_id=5)
    ctx.bot = NS(send_media_group=group, send_photo=photo, send_message=first, edit_message_text=edit, delete_message=delete)
    await bot.send_album(ctx, 1, db.post(pid)["content"]["_render"]["feed"], "Carrossel")
    assert log_[-2:] == ["Carrossel", None] and "álbum" in log_, log_
    log_.clear()
    gate = asyncio.Event()
    bot.background(ctx, 1, gate.wait(), "criar o post")
    for _ in range(12):
        await sleep(0)
    gate.set()
    await drain(ctx)
    for _ in range(5):
        await sleep(0)
    bot.asyncio.sleep = sleep
    assert "Ainda trabalhando: criar o post (2 min)" in log_[0] and "(3 min)" in log_[1] and log_[-1] == "apagou", log_
    db.execute("DELETE FROM posts")
    print("sem timeout ok: clique antigo, álbum foto a foto, aviso de andamento")


async def test_reference():
    """Vídeo longo é lido uma vez e vira resumo; quem escreve não recebe link, canal nem transcrição."""
    prompts_seen, long = [], "Compre o curso da Ferramenta X. " * 3000

    async def fake(instructions, prompt, schema, **k):
        prompts_seen.append(prompt)
        if schema.__name__ == "ReferenceDigest":
            return schema(subject="Memória para agentes", context="c", importance="i", what_it_is="w", how_to_apply=["passo"],
                          facts=[{"fact": "30%", "public_source": "IBGE"}, {"fact": "10x", "public_source": None}],
                          promoted=["Ferramenta X"])
        return NS(candidates=[])
    real, llm.structured = llm.structured, fake
    _, refs = await research.research(n=1, request=f"faz um post{research.VIDEO_MARK}{long}")
    assert len(prompts_seen[0]) > len(long) and len(prompts_seen[1]) < 12000 and long[:200] not in prompts_seen[1]
    assert "Memória para agentes" in refs and "fonte pública: IBGE" in refs and "Não entra no post: Ferramenta X" in refs

    async def broken(*a, **k):
        raise RuntimeError("fora do ar")
    llm.structured = broken
    assert await research.digest("x" * 50000, "p") == "x" * 12000, "sem resumo, segue como antes"
    llm.structured = real
    topic = {"title": "T", "_refs": refs, "sources": [{"name": "Vídeo do canal X", "url": "https://youtu.be/x"}],
             "data_points": [{"fact": "30%", "source_url": "https://youtu.be/x"}]}
    assert "youtu" not in json.dumps(content._brief(topic)) and content._brief(topic)["data_points"] == ["30%"]
    assert content._brief({"title": "T", "sources": [1]})["sources"] == [1], "pesquisa normal mantém as fontes"
    bad = json.loads(json.dumps(sample))
    bad["slides"][1]["source"], bad["slides"][1]["title"] = "Vídeo enviado pelo humano", "O que este vídeo mostra"
    assert any("referência enviada" in p for p in content._structure_problems(bad))
    assert any("menção à referência" in p for p in content.language_violations(bad))
    ok = {**sample, "caption_instagram": "Use este canal de vendas para atender melhor."}
    assert not any("menção à referência" in p for p in content.language_violations(ok))

    # vídeo enviado como arquivo: extrai o áudio de verdade, transcreve e segue como referência
    f, mute = Path(DATA) / "v.mp4", Path(DATA) / "mudo.mp4"
    base = [video._ffmpeg(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=5"]
    subprocess.run([*base, "-f", "lavfi", "-i", "sine", "-t", "3", str(f)], check=True)
    subprocess.run([*base, "-t", "1", str(mute)], check=True)
    assert video.audio_track(mute.read_bytes()) == (None, 0)
    ctx, got = context(), []
    ctx.bot.username, ctx.bot.id = "bot", 99

    async def heard(audio, name, secs):
        assert name == "video.mp3" and 2 <= secs <= 4, secs
        return "fala do vídeo"

    async def run(c, chat, **k):
        got.append(k["request"])
    keep = llm.transcribe, bot.run_research
    llm.transcribe, bot.run_research = heard, run

    def upd(path, size=None):
        async def down():
            return bytearray(path.read_bytes())

        async def get():
            return NS(download_as_bytearray=down)
        return NS(effective_chat=NS(id=1, type="private"), message=NS(
            caption="post para CFOs", video=NS(get_file=get, file_size=size or 1), document=None, message_id=8, reply_to_message=None))
    for u in (upd(f), upd(mute), upd(f, 30 * 1024 * 1024)):
        SENT.clear()
        await bot.on_video(u, ctx)
        await drain(ctx)
    llm.transcribe, bot.run_research = keep
    assert got == [f"post para CFOs{research.VIDEO_MARK}fala do vídeo"] and research.is_reference(got[0]), got
    assert "20 MB" in SENT[-1][0]
    print("referência ok: vídeo longo vira resumo, sem link nem canal para quem escreve, arquivo de vídeo transcrito")


async def test_runway_warning():
    ctx, calls = context(), []

    async def rerender(c, chat, pid, what, media=None):
        calls.append(media)
    real, bot.rerender = bot.rerender, rerender
    pid = new_post("review")
    c = db.post(pid)["content"]
    c["_media"] = "runway"
    db.update_post(pid, content=c)  # layout tipográfico: o próximo (foto-cheia) usa foto
    await press(ctx, f"lay:{pid}")
    await drain(ctx)
    assert not calls and "gasta créditos" in SENT[-1][0]
    for choice in ("free", "rw"):
        await press(ctx, f"lay:{pid}:{choice}")
        await drain(ctx)
    c["_layout"]["instagram"] = "foto-cheia"  # o próximo não usa foto: nada a gastar, não pergunta
    db.update_post(pid, content=c)
    await press(ctx, f"lay:{pid}")
    await drain(ctx)
    bot.rerender = real
    assert calls == ["free", None, None], calls
    print("Runway ok: confirma antes de gastar créditos de novo")


async def test_voice_and_photo():
    from io import BytesIO

    from PIL import Image
    ctx = context()
    got = []

    async def research_(c, chat, **k):
        got.append(k["request"])
    long = "quero um post sobre custo de nuvem " * 12

    class Audio:
        async def create(self, **k):
            assert k["file"][0].endswith(".ogg") and k["languages"] == ["pt"] and "language" not in k
            return NS(text=long)
    llm._client = NS(audio=NS(transcriptions=Audio()))

    def tg_file(data, **k):
        async def get():
            async def down():
                return bytearray(data)
            return NS(download_as_bytearray=down)
        return NS(get_file=get, file_size=len(data), **k)

    def update(**k):
        return NS(effective_chat=NS(id=1, type="private"), message=NS(**{
            "caption": None, "voice": None, "audio": None, "document": None, "photo": [], "message_id": 7,
            "reply_to_message": None, **k}))
    real, bot.run_research = bot.run_research, research_
    db.set_awaiting(1, "request")
    await bot.on_voice(update(voice=tg_file(b"x", duration=60)), ctx)
    await drain(ctx)
    bot.run_research, llm._client = real, None
    assert got and not research.is_reference(got[0]) and research.is_reference(long), "áudio longo é pedido, não referência"
    assert abs(db.cost("voice", 7) - 0.0045) < 1e-9
    group = update(voice=tg_file(b"x", duration=1))
    group.effective_chat.type, ctx.bot.id, ctx.bot.username = "group", 99, "bot"
    assert not bot.for_me(group, ctx, ""), "em grupo, só resposta ao bot"

    # foto: vai para a capa, em um layout que usa foto, sem Runway
    def png(w, h):
        b = BytesIO()
        Image.new("RGBA", (w, h), "red").save(b, "PNG")
        return b.getvalue()
    saved = []

    async def save(topic_id, pillar, c, version, photos=None, **k):
        saved.append((c, photos))
        return db.add_post(topic_id, {**c, "_render": {}}, "", photos, version)

    async def preview(*a):
        pass
    real = content._save, bot.send_preview
    content._save, bot.send_preview = save, preview
    pid = new_post("review")
    db.set_awaiting(1, "cover", pid)
    SENT.clear()
    await bot.on_photo(update(document=tg_file(b"isto nao e imagem")), ctx)
    await bot.on_photo(update(document=tg_file(png(300, 400))), ctx)
    assert db.awaiting(1) == ("cover", pid) and not saved and "JPG ou PNG" in SENT[0][0] and "pequena" in SENT[1][0]
    await bot.on_photo(update(document=tg_file(png(1200, 1500))), ctx)
    await drain(ctx)
    c, pics = saved[0]
    assert c["_layout"]["instagram"] == "foto-cheia" and c["_media"] == "free" and Image.open(pics[0]).size == (1200, 1500)
    assert "enviada por você" in photos.credit_line(c["_photo"]) and db.awaiting(1)[0] is None
    # foto sem pedido: confirma antes
    pid = new_post("review")
    await bot.on_photo(update(photo=[tg_file(png(1024, 1280))]), ctx)
    assert len(saved) == 1 and SENT[-1][1].inline_keyboard[0][0].callback_data == f"cv:{pid}:7"
    await press(ctx, f"cv:{pid}:7")
    await drain(ctx)
    assert len(saved) == 2
    content._save, bot.send_preview = real
    print("voz e foto ok: áudio longo vira pedido, foto enviada vai para a capa")


async def main():
    await test_partial_publish()
    await test_buttons()
    await test_messages()
    await test_content()
    await test_sources()
    await test_updates()
    test_week()
    await test_cleanup()
    await test_metrics()
    await test_cancel()
    test_stop_words()
    await test_stop_and_draft()
    await test_no_timeouts()
    await test_reference()
    await test_runway_warning()
    await test_voice_and_photo()


asyncio.run(main())
