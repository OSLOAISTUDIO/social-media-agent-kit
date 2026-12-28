"""Bot do Telegram: conversa com o humano e orquestra pesquisa → aprovação → criação → aprovação → publicação.

Callbacks (botões):
  n:<qtd>              quantos posts na semana (em seguida pergunta se há tema indicado)
  tm:<week>:y|n        indicar um tema (texto livre: geral ou título + link) / pode pesquisar
  ap:<topic>           aprovar tema          rj:<topic>   outra ideia        dr:<topic>  direcionar
  md:<topic>:runway|higgsfield|free          com que gerador criar as imagens e a capa animada
  ok:<post>            aprovar post          adj:<post>   pedir ajustes
  pub:<post>:now|slot  publicar agora / no próximo horário sugerido
  when:<post>          escolher dia e horário (texto livre)   at:<post>:<epoch>  confirmar agendamento
  cp:<post>            outra legenda         cd:<post>    direcionar a legenda
  lay:<post>[:rw|free] trocar layout (post do Runway ou Higgsfield: confirma antes de gastar)
  ph:<post>            outra foto            up:<post>    enviar uma foto para a capa
  cv:<post>:<msg>      usar na capa a foto já enviada     bk:<post>  voltar aos botões do post
  tw:<tweet>:ok|new|dir|no   aprovar / outro tweet / direcionar / descartar
  twp:<tweet>:now|slot postar o tweet agora / no próximo horário do X     tww:<tweet>  escolher horário
  twat:<tweet>:<epoch> confirmar agendamento do tweet              twr:<tweet>  tentar de novo
  xs:<campo>:<valor>   configurações da frente X (/x)
  dc:<topic>           continuar a criação parada        dk:<topic>  guardar o rascunho por 30 min
  dx:<topic>           excluir do banco o que foi criado
"""
from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import re
import traceback
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import ForceReply, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, InputMediaPhoto, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from . import (claude, cleanup, content, costs, db, layouts, llm, metrics, photos, prompts, publisher, research, reviewer,
               runway, updates, video, watchdog, xarm)
from .config import BRAND_NAME, brand, cfg
from .models import Intent, ScheduleParse

log = logging.getLogger(__name__)
TZ = ZoneInfo(cfg.timezone)
e = html.escape

GEN_ICON = {"runway": "🎬", "higgsfield": "✨"}  # botões dos geradores pagos (photos.PAID)

# Assunto da marca nas mensagens do bot ([research] short; sem ele, o subject)
SUBJECT = brand["research"].get("short") or brand["research"]["subject"]

HELP = (
    f"<b>Agent de social media · {e(BRAND_NAME)}</b>\n\n"
    f"Toda segunda eu pergunto quantos posts fazer e se você quer indicar um tema (geral ou um conteúdo "
    f"específico, com título e link). Sem tema, pesquiso o que está em alta em {e(SUBJECT)} "
    "e trago as opções para sua aprovação. Depois do OK, crio carrossel, stories e legendas, "
    "mando para aprovação e publico via Buffer.\n\n"
    "/semana  começa (ou recomeça) o ciclo da semana\n"
    "/novopost &lt;assunto&gt;  pede um post avulso\n"
    "/pesquisar &lt;foco&gt;  refaz a pesquisa da semana com um direcionamento\n"
    "/status  situação da semana e custo\n"
    "/pendentes  reenvia temas, posts e tweets esperando você\n"
    "/calendario  o que está agendado e as vagas livres nas próximas duas semanas\n"
    "/resultados  quais posts renderam mais (eu uso isso para escolher os próximos temas)\n"
    "/cancelar  para o que estou fazendo ou a pergunta que ficou aberta\n"
    "/verificar  confere se o último post saiu em todas as redes\n"
    "/x  frente X (Twitter): ligar, desligar, só X, tweets por semana, linguagem e tom\n"
    "/tweet &lt;assunto&gt;  pede um tweet de opinião\n\n"
    "Antes de chegar a você, cada etapa passa pelo Revisor (Claude), e posts que ganham com movimento "
    "recebem um slide animado do Agent Vídeo.\n\n"
    "Também pode escrever livremente (\"faz um post sobre X\") ou mandar um link, vídeo do YouTube ou texto "
    "de referência (ou o próprio arquivo de vídeo, até 20 MB). A referência é matéria-prima: o post explica o assunto, "
    "por que importa e como aplicar, sem citar o material. Mensagem de voz também vale, em qualquer resposta. "
    "Para interromper o que estou fazendo, escreva \"parar\" ou use /cancelar. "
    "Para usar uma foto sua na capa, mande a foto (de preferência como arquivo) quando o post estiver em aprovação."
)


# ---------------- utilidades ----------------

def week_start(d: date | None = None) -> str:
    d = d or datetime.now(TZ).date()
    return (d - timedelta(days=d.weekday())).isoformat()


DIAS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


def fmt(dt: datetime) -> str:
    return f"{DIAS[dt.weekday()]}, {dt:%d/%m às %H:%M}"


def allowed(update: Update) -> bool:
    if not update.effective_chat:
        return False
    cid = update.effective_chat.id
    return cid in cfg.allowed_chat_ids or cid in db.aliases_of(cfg.allowed_chat_ids)


async def on_migrate(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """O Telegram converteu um grupo autorizado em supergrupo (novo ID): o agente passa a usar o novo."""
    msg = update.message
    old, new = msg.migrate_from_chat_id, update.effective_chat.id
    if old in cfg.allowed_chat_ids:
        db.add_alias(old, new)
        log.info("grupo %s virou supergrupo %s", old, new)
        await say(ctx, new, f"O grupo virou supergrupo e ganhou um novo ID ({new}). Já estou atendendo aqui. "
                            "Quando puder, troque o ID antigo por este em TELEGRAM_ALLOWED_CHAT_IDS no Railway.")


async def retry(call, attempts: int = 3):
    """Telegram às vezes demora a responder depois de uploads grandes: tenta de novo em timeout/rede."""
    for i in range(attempts):
        try:
            return await call()
        except RetryAfter as ex:
            await asyncio.sleep(float(getattr(ex, "retry_after", 5)) + 1)
        except BadRequest:  # herda de NetworkError, mas é mensagem recusada: repetir não adianta
            raise
        except (TimedOut, NetworkError):
            if i == attempts - 1:
                raise
            await asyncio.sleep(3 * (i + 1))
    return await call()


def chunks(text: str, limit: int = 4000) -> list[str]:
    """Divide o texto nas quebras de linha (cada linha abre e fecha as próprias tags HTML): cortar no meio de
    uma tag faz o Telegram recusar a mensagem inteira."""
    lines: list[str] = []
    for line in text.split("\n"):
        if len(line) <= limit:
            lines.append(line)
        else:  # linha maior que uma mensagem: sai em partes, sem formatação
            plain = html.unescape(re.sub(r"<[^>]+>", "", line))
            lines += [e(plain[k:k + limit // 2]) for k in range(0, len(plain), limit // 2)]
    out = [lines[0]]
    for line in lines[1:]:
        if len(out[-1]) + 1 + len(line) <= limit:
            out[-1] += "\n" + line
        else:
            out.append(line)
    return [c for c in out if c.strip()]


async def say(ctx: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, kb: Kb | None = None):
    parts = chunks(text)
    msg = None
    for i, part in enumerate(parts, 1):  # os botões vão na última parte
        msg = await retry(lambda: ctx.bot.send_message(chat_id, part, parse_mode=ParseMode.HTML,
                                                       reply_markup=kb if i == len(parts) else None,
                                                       disable_web_page_preview=True), attempts=5)
    return msg


async def ask(ctx: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, placeholder: str):
    """Pergunta que espera texto livre. Em grupo (chat_id negativo) abre o campo de resposta ao bot,
    que é o que o Telegram entrega ao bot com o modo de privacidade ligado."""
    markup = ForceReply(input_field_placeholder=placeholder) if chat_id < 0 else None
    if chat_id < 0:
        text += "\n<i>Responda a esta mensagem.</i>"
    return await retry(lambda: ctx.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup))


# Tudo em andamento: (chat, o que é, trava, pode parar?). Espelhado no banco, porque um reinício mata as tarefas.
RUNNING: dict[asyncio.Task, tuple[int, str, str | None, bool]] = {}
SLOW_S = 120  # tarefa mais longa que isso ganha um aviso de andamento
DRAFT_MIN = 30  # prazo de um rascunho guardado
CREATING = asyncio.Lock()  # um post por vez: o rodízio de layouts vê o anterior e o servidor não abre 5 navegadores
BUSY: set[str] = set()  # "post:3", "topic:7"...: tarefas em andamento, para um segundo clique não repetir


def save_running() -> None:
    db.set_setting("running", json.dumps([x[:3] for x in RUNNING.values()]))


async def heartbeat(ctx, chat_id: int, label: str, cancel: bool):
    """Tarefa longa não fica muda: uma mensagem só, atualizada a cada minuto e apagada no fim."""
    minutes, msg = SLOW_S / 60, None
    await asyncio.sleep(SLOW_S)
    try:
        while True:
            text = (f"⏳ Ainda trabalhando: {e(label)} ({minutes:.0f} min)." +
                    (" Para interromper, responda \"parar\"." if cancel else ""))
            try:
                if msg:
                    await ctx.bot.edit_message_text(text, chat_id, msg.message_id)
                else:
                    msg = await ctx.bot.send_message(chat_id, text)
            except NetworkError as ex:  # é só um aviso: tenta de novo no próximo minuto
                log.warning("aviso de andamento falhou: %s", ex)
            await asyncio.sleep(60)
            minutes += 1
    finally:
        if msg:
            try:
                await ctx.bot.delete_message(chat_id, msg.message_id)
            except NetworkError as ex:
                log.warning("aviso de andamento não apagado: %s", ex)


def background(ctx: ContextTypes.DEFAULT_TYPE, chat_id: int, coro, label: str, kb: Kb | None = None,
               lock: str | None = None, cancel: bool = True):
    """Roda tarefas longas (pesquisa, criação, publicação) sem travar o bot e reporta erros no chat.
    kb: botões da mensagem clicada, que voltam junto com o erro. lock: impede a mesma tarefa em paralelo.
    cancel=False: publicação em curso, que o /cancelar não interrompe (ficaria pela metade)."""
    if lock and lock in BUSY:
        coro.close()
        ctx.application.create_task(say(ctx, chat_id, "Já estou cuidando disso. Aviso aqui quando terminar."))
        return
    if lock:
        BUSY.add(lock)

    async def runner():
        beat = asyncio.create_task(heartbeat(ctx, chat_id, label, cancel))
        try:
            await coro
        except asyncio.CancelledError:
            log.info("%s: cancelado pelo humano", label)
        except Exception as ex:
            log.error("%s falhou:\n%s", label, traceback.format_exc())
            await say(ctx, chat_id, f"Não consegui concluir: {e(label)}.\n<code>{e(str(ex)[:600])}</code>\n" +
                      ("Tente de novo nos botões abaixo." if kb else
                       "Tente de novo. O que ficou parado (temas, posts e tweets) volta com /pendentes."), kb)
        finally:
            beat.cancel()
            BUSY.discard(lock)
    task = ctx.application.create_task(runner())
    RUNNING[task] = (chat_id, label, lock, cancel)
    save_running()
    task.add_done_callback(lambda t: (RUNNING.pop(t, None), save_running()))


GONE = "Esse post foi excluído do banco. Para um novo, use /novopost."


async def closed(ctx, chat_id: int, post_id: int) -> bool:
    """True (e avisa) se o botão é de um post já publicado ou de uma versão antiga."""
    p = db.post(post_id)
    if p["status"] == "published":
        await say(ctx, chat_id, "Esse post já foi publicado.")
        return True
    if p["status"] == "deleted":
        await say(ctx, chat_id, GONE)
        return True
    if db.row("SELECT id FROM posts WHERE topic_id = ? AND id > ?", p["topic_id"], post_id):
        await say(ctx, chat_id, "Esse botão é de uma versão antiga do post. Use /pendentes para ver a atual.")
        return True
    return False


def topic_text(t: dict, label: str) -> str:
    p = t["payload"]
    s = p["scores"]
    total = round(sum(s.get(k, 0) * w for k, w in research.WEIGHTS.items()), 2)
    uses = p.get("practical_uses") or []
    lines = [
        f"<b>{e(label)} · {e(p['title'])}</b>",
        f"<i>{e(p['headline'])}</i>",
        f"Tipo: {e(p.get('angle', '—'))}",
        "",
        "<b>Por que agora</b>", e(p["why_now"]),
        "",
        "<b>Dados</b>",
        *[f"• {e(d['fact'])} (<a href=\"{e(d['source_url'])}\">fonte</a>)" for d in p["data_points"]],
        "",
        "<b>O que o post vai trabalhar</b>", e(p["synopsis"]),
        *(["", "<b>Aplicações práticas</b>", *[f"• {e(u)}" for u in uses]] if uses else []),
        *(["", "<b>Pegada narrativa</b>", e(p["narrative"])] if p.get("narrative") else []),
        "",
        "<b>Roteiro</b>",
        *[f"{i}. {e(x)}" for i, x in enumerate(p["outline"], 1)],
        "",
        f"<b>Pilar {e(BRAND_NAME)}</b> {e(p['pillar'])}",
        f"<b>Score</b> {total}/10 · viral {s['momentum']} · novidade {s.get('novelty', '—')} · "
        f"relevância {s['relevance']} · autoridade {s['ownability']}",
        *([e(reviewer.topic_line(p["_review_topic"]))] if p.get("_review_topic") else []),
        "",
        "<b>Fontes para conferir</b>",
        *[f"• <a href=\"{e(src['url'])}\">{e(src['name'])}</a>{' · ' + e(src['date']) if src.get('date') else ''}"
          for src in p["sources"]],
    ]
    return "\n".join(lines)


def topic_kb(topic_id: int) -> Kb:
    return Kb([[Btn("✅ Aprovar tema", callback_data=f"ap:{topic_id}")],
               [Btn("🔄 Outra ideia", callback_data=f"rj:{topic_id}"),
                Btn("🧭 Direcionar", callback_data=f"dr:{topic_id}")]])


def post_kb(post_id: int, c: dict | None = None) -> Kb:
    rows = [[Btn("✅ Aprovar post", callback_data=f"ok:{post_id}"),
             Btn("✏️ Pedir ajustes", callback_data=f"adj:{post_id}")],
            [Btn("📝 Outra legenda", callback_data=f"cp:{post_id}"),
             Btn("🧭 Direcionar legenda", callback_data=f"cd:{post_id}")]]
    # Trocar layout e Outra foto só re-renderizam: nenhum custo de texto
    extra = []
    if len(layouts.rotation("instagram")) > 1:
        extra.append(Btn("🔁 Trocar layout", callback_data=f"lay:{post_id}"))
    if c and (c.get("_photo") or {}).get("pool"):
        extra.append(Btn("🖼 Outra foto", callback_data=f"ph:{post_id}"))
    if any(layouts.get("instagram", x)["image"] != "none" for x in layouts.rotation("instagram")):
        extra.append(Btn("📷 Enviar foto", callback_data=f"up:{post_id}"))
    return Kb(rows + ([extra] if extra else []))


def layout_line(c: dict) -> str:
    """'Layout B (tipográfico) · próximo: C' para a prévia."""
    lay = layouts.of(c, "instagram")
    rot = layouts.rotation("instagram")
    if len(rot) < 2:
        return ""
    nxt = layouts.get("instagram", layouts.following("instagram", lay["id"]))
    return f"Layout {e(lay['name'])} · próximo: {e(nxt['name'])}"


def when_kb(post_id: int) -> Kb:
    return Kb([[Btn("🚀 Pode postar agora", callback_data=f"pub:{post_id}:now")],
               [Btn(f"🗓 {fmt(publisher.next_slot())}", callback_data=f"pub:{post_id}:slot")],
               [Btn("📅 Escolher dia e horário", callback_data=f"when:{post_id}")]])


# ---------------- ciclo semanal ----------------

async def ask_week(ctx: ContextTypes.DEFAULT_TYPE, chat_id: int | None = None):
    chat_id = chat_id or db.resolve_chat(cfg.allowed_chat_ids[0])
    xs = xarm.settings()
    if xarm.mode() == "only":  # só X: a semana é de tweets, sem pergunta de posts
        await say(ctx, chat_id, f"Bom dia. Semana da {e(BRAND_NAME)} no X: vou preparar {xs['per_week']} tweets de opinião "
                                f"ao longo da semana (linguagem {e(xs['language'])}, tom {e(xs['tone'])}) e mando cada um "
                                "para você aprovar. Mude em /x. Para um tweet agora: /tweet &lt;assunto&gt;.")
        return
    kb = Kb([[Btn(str(n), callback_data=f"n:{n}") for n in range(1, 6)],
             [Btn("Nenhum esta semana", callback_data="n:0")]])
    # Ciclo semanal vai só para o chat principal (o primeiro de TELEGRAM_ALLOWED_CHAT_IDS, ex.: o grupo).
    xline = (f"\nFrente X ligada: {xs['per_week']} tweets na semana, em paralelo (mude em /x)."
             if xarm.mode() == "on" else "")
    await say(ctx, chat_id, f"Bom dia. Começando a semana de conteúdo da {e(BRAND_NAME)}{xline}\n"
                            "<b>Quantos posts faço esta semana?</b>", kb)
    # depois do envio: se o Telegram falhar, a semana segue sem registro e a pergunta volta na próxima subida
    db.update_week(db.get_or_create_week(week_start())["id"], status="asking")


async def weekly_job(ctx: ContextTypes.DEFAULT_TYPE):
    await ask_week(ctx)


def missed_week(now: datetime | None = None) -> bool:
    """A pergunta desta semana já deveria ter saído e o bot estava fora do ar. Instalação nova não conta."""
    now = now or datetime.now(TZ)
    h, m = map(int, cfg.weekly_time.split(":"))
    due = datetime.fromisoformat(week_start(now.date())).replace(hour=h, minute=m, tzinfo=TZ) + timedelta(days=cfg.weekly_day)
    return bool(cfg.allowed_chat_ids and xarm.mode() != "only" and now >= due and db.row("SELECT id FROM weeks LIMIT 1")
                and not db.row("SELECT id FROM weeks WHERE week_start = ?", week_start(now.date())))


async def run_research(ctx, chat_id: int, *, week_id: int | None, slots: int, direction: str | None = None,
                       request: str | None = None, label_prefix: str = "Tema"):
    """Pesquisa, guarda candidatos (os primeiros como propostos, o resto como reserva) e envia ao humano."""
    origin = "request" if request else "weekly"
    if not request:
        await say(ctx, chat_id, f"Pesquisando {e(SUBJECT)}. Leva alguns minutos.")
    elif research.is_reference(request):
        await say(ctx, chat_id, "Lendo as referências enviadas. Vou usar só elas, sem buscar outras fontes.")
    else:
        await say(ctx, chat_id, f"Apurando o assunto: <i>{e(request[:300])}</i>.")
    meter = costs.Meter()
    costs.current.set(meter)  # vale só para esta tarefa
    brief = request or direction
    if request:
        request = request.removeprefix(research.BRIEF_MARK)
    sent = request or direction
    # Revisor, etapa 0: afina o pedido antes de pesquisar (links e textos de referência seguem como vieram)
    if direction:
        direction = await reviewer.optimize_brief(direction, "direcionamento da pesquisa da semana")
    if request and not research.is_reference(brief):
        request = await reviewer.optimize_brief(request, "pedido de post")
    if (request or direction) != sent:
        await say(ctx, chat_id, f"{e(reviewer.label())} afinou o pedido: <i>{e((request or direction)[:400])}</i>")
    if request and not research.is_reference(brief):  # afinado e mais longo, continua sendo um pedido
        request = research.BRIEF_MARK + request
    res, refs = await research.research(n=research.candidates_for(slots), direction=direction, request=request)
    if not res.candidates:
        raise RuntimeError("a pesquisa não trouxe nenhum tema; tente de novo ou mude o foco")
    # Revisor, etapa 1: dentro do tema-macro? o que a pesquisa diz está nas fontes? (1 ajuste por tema)
    res, notes = await reviewer.screen_topics(res, refs)
    batch = f"{origin}-{uuid.uuid4().hex[:8]}"
    db.add_cost("research", batch, meter.as_dict())
    ids = []
    for i, cand in enumerate(res.candidates):
        status = "proposed" if i < slots else "backlog"
        payload = cand.model_dump()
        if refs:  # referências enviadas: seguem com o tema até a escrita e a revisão (só elas valem)
            payload["_refs"] = refs[:12000]
        if notes[i]:
            payload["_review_topic"] = notes[i]
        ids.append(db.add_topic(week_id, payload, status, origin, batch, brief))
    if week_id:
        db.update_week(week_id, status="proposing")
    if claude.notice():
        await say(ctx, chat_id, e(claude.notice().replace("Revisor e Agent Vídeo não rodaram",
                                                          "o Revisor não conferiu os temas")))
    await say(ctx, chat_id, f"<b>Leitura da semana</b>\n{e(res.landscape)}")
    for i, tid in enumerate(ids[:slots], 1):
        label = f"{label_prefix} {i} de {slots}" if slots > 1 else label_prefix
        await say(ctx, chat_id, topic_text(db.topic(tid), label), topic_kb(tid))


async def research_with_theme(ctx, chat_id: int, week_id: int, text: str):
    """Tema indicado na pergunta da semana.
    Sem link: vira o direcionamento da semana. Com link: o primeiro post sai em cima do conteúdo
    ("Seu tema"); se a semana tiver mais posts, os demais seguem a pesquisa normal."""
    w = db.row("SELECT * FROM weeks WHERE id = ?", week_id)
    n = max(w["n_posts"] or 1, 1)
    if not research.is_reference(text):
        db.update_week(week_id, direction=text)
        await run_research(ctx, chat_id, week_id=week_id, slots=n, direction=text)
        return
    await run_research(ctx, chat_id, week_id=week_id, slots=1, request=text, label_prefix="Seu tema")
    if n > 1:
        await run_research(ctx, chat_id, week_id=week_id, slots=n - 1, direction=w["direction"])


async def propose_replacement(ctx, chat_id: int, old: dict):
    nxt = db.next_backlog(old["batch"]) if old.get("batch") else None
    if nxt:
        db.set_topic_status(nxt["id"], "proposed")
        await say(ctx, chat_id, topic_text(nxt, "Nova ideia"), topic_kb(nxt["id"]))
        return
    # Reserva acabou: nova pesquisa mantendo o mesmo foco.
    await run_research(ctx, chat_id, week_id=old["week_id"], slots=1,
                       direction=old["brief"] if old["origin"] == "weekly" else None,
                       request=old["brief"] if old["origin"] == "request" else None, label_prefix="Nova ideia")


# ---------------- criação e revisão ----------------

async def send_album(ctx, chat_id: int, files: list[str], caption: str):
    """Prévia leve: o Telegram reduz toda foto para ~1280 px, então mandar o original só arrisca timeout.
    Se o álbum não passar, vai foto a foto."""
    pics = [await asyncio.to_thread(runway.jpeg, Path(f)) for f in files]
    for k in range(0, len(pics), 10):
        group, cap = pics[k:k + 10], caption if k == 0 else None
        try:
            if len(group) < 2:
                raise TimedOut("álbum de uma foto só")
            media = [InputMediaPhoto(b, caption=None if j else cap) for j, b in enumerate(group)]
            await retry(lambda: ctx.bot.send_media_group(chat_id, media), attempts=2)
        except NetworkError as ex:
            log.info("enviando foto a foto (%s)", ex)
            for j, b in enumerate(group):
                await retry(lambda: ctx.bot.send_photo(chat_id, b, caption=None if j else cap))


async def send_preview(ctx, chat_id: int, post_id: int):
    p = db.post(post_id)
    c = p["content"]
    feed, story = c["_render"]["feed"], c["_render"]["story"]
    t = db.topic(p["topic_id"])
    failed: list[str] = []

    async def part(label: str, call):
        # Uma parte que falha (ex.: timeout do Telegram) não pode impedir os botões de chegarem.
        try:
            await call()
        except Exception as ex:
            log.warning("prévia: %s falhou (%s)", label, ex)
            failed.append(label)

    lay = layout_line(c)
    await part("cabeçalho", lambda: say(ctx, chat_id, f"<b>Post pronto para aprovação · versão {p['version']}</b>\n"
                                                      f"{e(t['title'])}" + (f"\n{lay}" if lay else "")))
    for group, name in ((feed, "Carrossel"), (story, "Stories")):
        await part(name, lambda: send_album(ctx, chat_id, group, name))
    li = c["_render"].get("linkedin")
    if li and li["images"] and "linkedin" in cfg.networks:
        name = f"LinkedIn · {layouts.get('linkedin', li['layout'])['name']}"
        await part("LinkedIn", lambda: send_album(ctx, chat_id, li["images"][:10], name))
    gen = photos.PAID.get(c.get("_media"))
    for key, label in (("cover_video", f"Capa animada ({gen.NAME})" if gen else "Capa animada"), ("video", None)):
        vid = c["_render"].get(key)
        if vid and Path(vid["mp4"]).exists():
            what = label or f"Slide {vid['index'] + 1} animado"
            cap = f"{what}: vai como vídeo no carrossel do Instagram (LinkedIn e stories usam a imagem)."
            await part("vídeo", lambda vid=vid, cap=cap: retry(lambda: ctx.bot.send_video(
                chat_id, Path(vid["mp4"]).read_bytes(), caption=cap, supports_streaming=True, width=1080, height=1350),
                attempts=2))
    await send_captions(ctx, chat_id, c, part)
    await send_approval(ctx, chat_id, post_id, failed)


async def send_captions(ctx, chat_id: int, c: dict, part=None):
    async def plain(label, call):
        await call()
    part = part or plain
    await part("legenda Instagram", lambda: say(ctx, chat_id, f"<b>Legenda Instagram</b>\n\n{e(c['caption_instagram'])}"))
    if "linkedin" in cfg.networks:
        await part("legenda LinkedIn", lambda: say(ctx, chat_id, f"<b>Legenda LinkedIn</b>\n\n{e(c['caption_linkedin'])}"))


def post_cost(p: dict) -> dict[str, float]:
    """Custo do post por agente: pesquisa do tema + criação, ajustes, revisões, vídeo e legendas."""
    t = db.topic(p["topic_id"])
    research_split = db.cost_split("research", t["batch"]) if t.get("batch") else {}
    return db.merge(research_split, db.cost_split("draft", p["topic_id"]), db.topic_posts_split(p["topic_id"]))


def cost_lines(split: dict[str, float]) -> str:
    lines = f"Custo: {costs.split_line(split)}"
    if reviewer.active() or split.get("reviewer"):
        lines += f"\nGasto no {e(reviewer.label())}: <b>{costs.usd(split.get('reviewer', 0.0))}</b>"
    return lines


async def send_approval(ctx, chat_id: int, post_id: int, failed: list[str] | None = None):
    p = db.post(post_id)
    c = p["content"]
    t = db.topic(p["topic_id"])
    warn = c["_render"].get("overflow")
    note = f"\n⚠️ Slides com texto apertado: {', '.join(warn)}" if warn else ""
    if (c["_render"].get("linkedin") or {}).get("overflow"):
        note += "\n⚠️ Peça do LinkedIn com texto apertado: confira ou peça um ajuste começando com \"no LinkedIn\"."
    if failed:
        note += f"\n⚠️ Não chegou: {', '.join(dict.fromkeys(failed))}. Use /pendentes para reenviar a prévia."
    rv = c.get("_review")
    if rv and rv.get("scores"):
        status = "aprovado" if rv["approved"] else "com ressalvas"
        note += f"\nRevisão editorial: {status}, nota mínima {rv['min']}/10."
    rvw = c.get("_reviewer") or {}
    for stage, name in (("plan", "plano do post"), ("post", "post pronto"), ("captions", "legendas")):
        if rvw.get(stage):
            note += f"\n{e(reviewer.summary(rvw[stage]).replace(reviewer.label(), reviewer.label() + ' · ' + name))}"
    v = c.get("_video")
    if v and v.get("needed", True) and c["_render"].get("video"):
        note += f"\nAgent Vídeo: slide animado ({e(v.get('reason', ''))})."
    elif v and not v.get("needed", True):
        note += f"\nAgent Vídeo: sem vídeo neste post ({e(v.get('reason', ''))})."
    if c.get("_layout_note"):
        note += f"\n⚠️ {e(c['_layout_note'])}"
    if photos.credit_line(c.get("_photo")):
        note += f"\nFotos: {e(photos.credit_line(c['_photo']))}"
    gen, used = photos.PAID.get(c.get("_media")), c.get(f"_{c.get('_media')}")
    if gen and used:
        note += f"\n{gen.NAME}: {gen.spent(used.get(gen.SPENT, 0))} neste post."
        if used.get("error"):
            note += f"\n⚠️ {gen.NAME} falhou, essa parte saiu no free: {e(used['error'][:160])}"
    li = c["_render"].get("linkedin")
    if li and li["format"] == "text" and "linkedin" in cfg.networks:
        note += "\nLinkedIn: só texto (a legenda abaixo, sem arte)."
    if claude.notice():  # Anthropic sem crédito ou fora: o post seguiu sem Revisor e sem vídeo
        note += "\n" + e(claude.notice())
    note += "\n" + cost_lines(post_cost(p))
    # As legendas não citam fontes: elas ficam aqui, para quem aprova conferir.
    srcs = post_sources(t["payload"], c)
    if srcs:
        note += "\n\n<b>Fontes deste post</b>\n" + "\n".join(srcs)
    nets = " e ".join(n.capitalize() if n != "linkedin" else "LinkedIn" for n in cfg.networks)
    await say(ctx, chat_id, f"Aprova este post para {nets}?{note}", post_kb(post_id, c))


def post_sources(topic: dict, content: dict) -> list[str]:
    """Fontes do tema (com link) e as citadas nos slides, sem repetição."""
    out, seen = [], set()
    for src in topic.get("sources", []):
        url = src.get("url") or ""
        key = url or src.get("name")
        if key and key not in seen:
            seen.add(key)
            out.append(f"• <a href=\"{e(url)}\">{e(src.get('name') or url)}</a>" if url.startswith("http")
                       else f"• {e(src.get('name') or url)}")
    for sl in content.get("slides", []):
        txt = (sl.get("source") or "").strip()
        if txt and txt not in seen:
            seen.add(txt)
            out.append(f"• {e(txt)} (slide)")
    return out[:10]


async def ask_when(ctx, chat_id: int, post_id: int):
    await say(ctx, chat_id, "Post aprovado. <b>Posso postar agora ou prefere agendar?</b>\n"
                            "O horário sugerido segue a grade da semana; também dá para escolher outro.", when_kb(post_id))


async def parse_when(ctx, chat_id: int, post_id: int, text: str, kind: str = "post"):
    now = datetime.now(TZ)
    r = await llm.structured("Você converte pedidos de agendamento em data e hora.", prompts.SCHEDULE.format(
        now=now.strftime("%Y-%m-%d %H:%M"), weekday=DIAS[now.weekday()], tz=cfg.timezone, text=text,
        default_time=cfg.slots[0].split()[1] if cfg.slots else "10:00"), ScheduleParse, fast=True)
    when = None
    if r.ok and r.datetime_local:
        try:
            when = datetime.fromisoformat(r.datetime_local).replace(tzinfo=TZ)
        except ValueError:
            when = None
    if not when or when < now + timedelta(minutes=10):
        db.set_awaiting(chat_id, "schedule" if kind == "post" else "tweet_when", post_id)
        await ask(ctx, chat_id, "Não entendi o horário (ou ele já passou). Pode escrever de novo? "
                                "Ex.: \"quinta às 18h\", \"amanhã 9h\", \"15/10 12:30\".", "Dia e horário")
        return
    if kind == "tweet":
        await say(ctx, chat_id, f"Agendo o tweet para <b>{fmt(when)}</b>?", Kb([
            [Btn("✅ Confirmar", callback_data=f"twat:{post_id}:{int(when.timestamp())}")],
            [Btn("📅 Escolher outro horário", callback_data=f"tww:{post_id}"),
             Btn("🚀 Postar agora", callback_data=f"twp:{post_id}:now")]]))
        return
    await say(ctx, chat_id, f"Agendo para <b>{fmt(when)}</b>?", Kb([
        [Btn("✅ Confirmar", callback_data=f"at:{post_id}:{int(when.timestamp())}")],
        [Btn("📅 Escolher outro horário", callback_data=f"when:{post_id}"),
         Btn("🚀 Postar agora", callback_data=f"pub:{post_id}:now")]]))


async def create_post(ctx, chat_id: int, topic_id: int, media: str = "free"):
    gen = photos.PAID.get(media)
    extra = f" As fotos e a capa animada vêm do {gen.NAME} (leva alguns minutos a mais)." if gen else ""
    db.save_draft(topic_id, chat_id=chat_id, media=media, expires_at=None)  # para retomar se parar no meio
    if CREATING.locked():
        await say(ctx, chat_id, "Tema aprovado. Está na fila: começo assim que terminar o post anterior.")
    async with CREATING:
        await say(ctx, chat_id, "Tema aprovado. Escrevendo o carrossel, stories e legendas." + extra)
        meter = costs.Meter()
        costs.current.set(meter)
        try:
            post_id = await content.create(topic_id, media)
        except BaseException:  # inclusive cancelado: o que já foi gasto entra na conta
            db.add_cost("draft", topic_id, meter.as_dict())
            raise
    db.add_cost("post", post_id, meter.as_dict())
    db.drop_draft(topic_id)
    await send_preview(ctx, chat_id, post_id)


# ---------------- parar, rascunho e exclusão ----------------

_WHAT = (r"(tudo|isso|a[íi]|agora|j[áa]|por favor|pfv|por enquanto|um pouco|aqui|bot|"
         r"(com )?(o|a|os|as|esse|essa|este|esta|isso|tudo)( (post|posts|cria[çc][ãa]o|produ[çc][ãa]o|processo|pesquisa|tarefa|"
         r"carrossel|conte[úu]do|tweet))?|de (criar|fazer|gerar|produzir|pesquisar|escrever)( (o|esse|este|a) \w+)?)")
# Mensagem que é só um pedido de parada. "Para quinta às 18h" e "para o LinkedIn, faz..." não passam.
STOP = re.compile(r"((por favor|pfv|ei|bot|opa|ok|calma)[,. ]+|n[ãa]o ?[,.] ?)?((pode|quero|vamos|favor|precisa)[ ,]+)?"
                  r"(par[ae]|parar|parem|stop|cancel[ae]r?|interromp[ae]|interromper|paus[ae]r?|suspend[ae]r?|abort[ae]r?)"
                  rf"([ ,]+{_WHAT})*[\s.!]*", re.I)
# Palavras soltas que podem ser um pedido de parada: quem decide é o modelo, e só com algo em andamento
MAYBE_STOP = re.compile(r"^par[ae]\b|\b(parar|parem|paus\w+|cancel\w+|interromp\w+|abort\w+|suspend\w+|stop|esque[çc]\w+|chega|"
                        r"segura|desist\w+|deixa (pra|para) l[áa]|n[ãa]o (quero|precisa) mais)\b", re.I)


def busy_in(chat_id: int) -> bool:
    return any(chat == chat_id and cancel for chat, _, _, cancel in RUNNING.values())


def draft_kb(topic_id: int, *kinds: str) -> Kb:
    text = {"dc": "▶️ Continuar", "dk": f"📝 Manter rascunho ({DRAFT_MIN} min)", "dx": "🗑 Excluir do banco"}
    return Kb([[Btn(text[k], callback_data=f"{k}:{topic_id}")] for k in kinds])


async def stop_all(ctx, chat_id: int):
    """Para as tarefas deste chat e esquece a pergunta em aberto. Publicação em curso segue até o fim.
    De cada post parado no meio, pergunta se o que foi criado fica em rascunho ou sai do banco."""
    waiting = db.awaiting(chat_id)[0]
    db.set_awaiting(chat_id, None)
    mine = [(t, label, lock, cancel) for t, (chat, label, lock, cancel) in RUNNING.items() if chat == chat_id]
    stopped = [x for x in mine if x[3]]
    for t, *_ in stopped:
        t.cancel()
    if stopped:  # só pergunta do rascunho depois que nada mais escreve nele
        await asyncio.wait([t for t, *_ in stopped], timeout=20)
    lines = [f"Parei: {e(label)}." for _, label, _, _ in stopped]
    if any(label.startswith(("apurar", "pesquisar", "buscar outra")) for _, label, _, _ in stopped):
        lines.append("Nada da pesquisa foi salvo.")
    if any((lock or "").startswith("post:") for _, _, lock, _ in stopped):
        lines.append("A versão anterior do post continua esperando você em /pendentes.")
    if waiting:
        lines.append("Não estou mais esperando a sua resposta.")
    if stopped:
        lines.append("O que já foi gasto com IA até aqui não volta.")
    if len(mine) > len(stopped):
        lines.append("A publicação que já começou segue até o fim, para não sair pela metade.")
    await say(ctx, chat_id, "\n".join(lines) or "Nada para cancelar. Para cancelar um post já agendado, apague-o no "
                                                "Buffer ou no Metricool.")
    for _, _, lock, _ in stopped:
        if (lock or "").startswith("topic:"):
            tid = int(lock.split(":")[1])
            await say(ctx, chat_id, f"<b>O que faço com o que já foi criado de \"{e(db.topic(tid)['title'])}\"?</b>\n"
                                    f"Rascunho: guardo por até {DRAFT_MIN} minutos para você continuar de onde parou, depois "
                                    "apago. Excluir: apago agora do banco, sem volta.", draft_kb(tid, "dk", "dx"))


async def purge(topic_id: int) -> bool:
    """Exclui tema, versões, rascunho e peças. False se o post já foi aprovado ou está em andamento."""
    posts = db.rows("SELECT id, status FROM posts WHERE topic_id = ?", topic_id)
    if f"topic:{topic_id}" in BUSY or any(p["status"] in ("approved", "published") or f"post:{p['id']}" in BUSY for p in posts):
        return False
    db.purge_topic(topic_id)
    await asyncio.to_thread(cleanup.clean_runs, {topic_id})
    return True


def schedule_draft(jq, topic_id: int, expires_at: str):
    wait = datetime.fromisoformat(expires_at) - datetime.now(TZ)
    jq.run_once(draft_job, when=max(wait, timedelta(seconds=5)), data=topic_id, name=f"draft-{topic_id}")


async def draft_job(ctx: ContextTypes.DEFAULT_TYPE):
    """Fim do prazo do rascunho. Se o humano retomou, o prazo foi limpo (ou renovado) e nada acontece."""
    tid = ctx.job.data
    d = db.draft(tid)
    if not d.get("expires_at") or datetime.fromisoformat(d["expires_at"]) > datetime.now(TZ) + timedelta(seconds=1):
        return
    title = db.topic(tid)["title"]
    if await purge(tid):
        await say(ctx, d["chat_id"], f"O rascunho de \"{e(title)}\" passou dos {DRAFT_MIN} minutos e foi apagado do banco.")


async def on_draft_button(ctx, chat_id: int, kind: str, tid: int):
    if kind == "dx":
        await say(ctx, chat_id, "Excluído do banco: tema, textos e peças desse post." if await purge(tid) else
                  "Não excluí: esse post já foi aprovado, publicado ou está em andamento.")
    elif kind == "dk":
        until = datetime.now(TZ) + timedelta(minutes=DRAFT_MIN)
        db.save_draft(tid, chat_id=chat_id, expires_at=until.isoformat())
        schedule_draft(ctx.application.job_queue, tid, until.isoformat())
        await say(ctx, chat_id, f"Rascunho guardado até {until:%H:%M}. Depois disso, apago do banco.", draft_kb(tid, "dc", "dx"))
    else:
        db.keep_draft(tid)
        done = db.row("SELECT id FROM posts WHERE topic_id = ? ORDER BY id DESC LIMIT 1", tid)
        job = send_preview(ctx, chat_id, done["id"]) if done else \
            create_post(ctx, chat_id, tid, db.draft(tid).get("media") or "free")
        background(ctx, chat_id, job, "criar o post", draft_kb(tid, "dc", "dx"), f"topic:{tid}")


async def revise_post(ctx, chat_id: int, post_id: int, feedback: str):
    await say(ctx, chat_id, "Entendido. Preparando a nova versão.")
    meter = costs.Meter()
    costs.current.set(meter)
    new_id = await content.revise(post_id, feedback)
    db.add_cost("post", new_id, meter.as_dict())
    await send_preview(ctx, chat_id, new_id)


async def use_photo(ctx, chat_id: int, post_id: int, path: Path):
    """Foto enviada pelo humano: nova versão com ela na capa."""
    await say(ctx, chat_id, "Colocando a sua foto na capa (mesmo texto).")
    meter = costs.Meter()
    costs.current.set(meter)
    new_id = await content.own_photo(post_id, path)
    if new_id is None:
        await say(ctx, chat_id, "Nenhum layout do rodízio usa foto na capa. Para incluir um: ./run.sh layouts.",
                  post_kb(post_id, db.post(post_id)["content"]))
        return
    db.add_cost("post", new_id, meter.as_dict())
    await send_preview(ctx, chat_id, new_id)


async def rerender(ctx, chat_id: int, post_id: int, what: str, media: str | None = None):
    """Trocar layout / Outra foto: nova versão com o mesmo texto."""
    meter = costs.Meter()
    costs.current.set(meter)
    if what == "layout":
        new_id = await content.switch_layout(post_id, media)
    else:
        new_id = await content.other_photo(post_id)
    if new_id is None or new_id == post_id:
        msg = ("Não há outra foto entre as candidatas. Para uma busca nova, use Pedir ajustes e diga como quer a foto."
               if what == "foto" else "O rodízio tem um layout só.")
        await say(ctx, chat_id, msg, post_kb(post_id, db.post(post_id)["content"]))
        return
    db.add_cost("post", new_id, meter.as_dict())
    await send_preview(ctx, chat_id, new_id)


async def do_publish(ctx, chat_id: int, post_id: int, mode: str, when: datetime | None = None):
    p = db.post(post_id)
    if p["status"] == "published":
        await say(ctx, chat_id, "Esse post já foi publicado.")
        return
    when = when or (publisher.asap() if mode == "now" else publisher.next_slot())
    via = "Buffer" if cfg.publisher == "buffer" else "Metricool"
    await say(ctx, chat_id, f"Enviando para o {via}.")
    try:
        out = await publisher.publish(post_id, when, now=mode == "now")
    except publisher.QueueFull as ex:
        # Nada foi criado: oferece outro horário ou postar na hora (que não ocupa a fila).
        await say(ctx, chat_id, f"{e(str(ex))}\nComo prefere seguir?", when_kb(post_id))
        return
    if cfg.publisher == "buffer":
        schedule_check(ctx.application.job_queue, chat_id, post_id, check_time(out, when, mode == "now"))
    failed = [x for x in out["posts"] if x.get("error")]
    if mode == "now":
        resumo = f"Publicando agora pelo {via}"
    else:
        resumo = f"Agendado no {via} para {fmt(when)}"
    r = p["content"]["_render"]
    vid = " com a capa animada" if r.get("cover_video") else ""
    vid += (" e" if vid else " com") + " o slide animado em vídeo" if r.get("video") else ""
    li = " e o post do LinkedIn" if "linkedin" in cfg.networks else ""
    if failed:  # o que já foi criado fica; só o resto precisa de nova tentativa
        how = ("Tente de novo só o que faltou:" if cfg.publisher == "buffer" else
               "No Metricool, agende à mão só o que faltou (o resto já está lá).")
        await say(ctx, chat_id, f"⚠️ {resumo}, mas {len(failed)} de {len(out['posts'])} publicações não entraram:\n" +
                  "\n".join(f"• {e(x['label'])}: {e(x['error'][:200])}" for x in failed) + f"\n{how}",
                  retry_kb(post_id) if cfg.publisher == "buffer" else None)
    else:
        await say(ctx, chat_id, f"Feito. {resumo}: carrossel no Instagram{vid}, {out['stories']} stories "
                                f"(mesmos slides do feed){li} ({len(out['posts'])} publicações).\n"
                                f"<b>Custo final do post</b>\n{cost_lines(post_cost(p))}")
    t = db.topic(p["topic_id"])
    if t["week_id"]:
        w = db.row("SELECT * FROM weeks WHERE id = ?", t["week_id"])
        done = db.week_published_count(w["id"])
        if w["n_posts"] and done >= w["n_posts"]:
            db.update_week(w["id"], status="done")
            await say(ctx, chat_id, "Semana fechada. Se quiser mais um post, use /novopost.")


async def regen_captions(ctx, chat_id: int, post_id: int, direction: str | None = None):
    await say(ctx, chat_id, "Escrevendo outra legenda." if not direction else "Reescrevendo a legenda com o direcionamento.")
    meter = costs.Meter()
    costs.current.set(meter)
    await content.new_captions(post_id, direction)
    db.add_cost("post", post_id, meter.as_dict())
    await send_captions(ctx, chat_id, db.post(post_id)["content"])
    await send_approval(ctx, chat_id, post_id)


# ---------------- frente X ----------------

def tweet_text(tw: dict) -> str:
    p = tw["payload"]
    st = p.get("settings") or {}
    lines = [f"<b>Tweet para aprovação</b>{' · sobre o post aprovado' if tw.get('post_id') else ''}", "",
             e(tw["text"]), "",
             f"<i>{len(tw['text'])}/{cfg.x_max_chars} caracteres · linguagem {e(st.get('language', '—'))} · "
             f"tom {e(st.get('tone', '—'))}</i>"]
    if p.get("angle"):
        lines.append(f"<b>Opinião</b> {e(p['angle'])}")
    if p.get("source_url", "").startswith("http"):
        lines.append(f"<b>Fonte</b> <a href=\"{e(p['source_url'])}\">{e(p.get('source_name') or p['source_url'])}</a>")
    if p.get("review"):
        lines.append(e(reviewer.summary(p["review"])))
    if claude.notice():
        lines.append(e(claude.notice().replace("Revisor e Agent Vídeo não rodaram", "o Revisor não conferiu este tweet")))
    lines.append(cost_lines(db.cost_split("tweet", tw["id"])))
    return "\n".join(lines)


def tweet_kb(tid: int) -> Kb:
    return Kb([[Btn("✅ Aprovar tweet", callback_data=f"tw:{tid}:ok")],
               [Btn("🔄 Outro tweet", callback_data=f"tw:{tid}:new"), Btn("🧭 Direcionar", callback_data=f"tw:{tid}:dir")],
               [Btn("✖️ Descartar", callback_data=f"tw:{tid}:no")]])


def tweet_when_kb(tid: int) -> Kb:
    return Kb([[Btn("🚀 Pode postar agora", callback_data=f"twp:{tid}:now")],
               [Btn(f"🗓 {fmt(publisher.next_x_slot())}", callback_data=f"twp:{tid}:slot")],
               [Btn("📅 Escolher dia e horário", callback_data=f"tww:{tid}")]])


async def make_tweet(ctx, chat_id: int, seed: dict, direction: str | None = None, avoid: str | None = None,
                     replaces: int | None = None):
    meter = costs.Meter()
    costs.current.set(meter)
    tid = await xarm.write(seed, direction, avoid)
    if replaces:  # só sai da fila quando o substituto existe
        db.update_tweet(replaces, status="discarded")
    db.add_cost("tweet", tid, meter.as_dict())
    await say(ctx, chat_id, tweet_text(db.tweet(tid)), tweet_kb(tid))


async def do_publish_tweet(ctx, chat_id: int, tid: int, mode: str, when: datetime | None = None):
    t = db.tweet(tid)
    if t["status"] == "published":
        await say(ctx, chat_id, "Esse tweet já foi enviado ao Buffer.")
        return
    when = when or (publisher.asap() if mode == "now" else publisher.next_x_slot())
    try:
        await publisher.publish_tweet(tid, when, now=mode == "now")
    except publisher.QueueFull as ex:
        await say(ctx, chat_id, f"{e(str(ex))}\nComo prefere seguir?", tweet_when_kb(tid))
        return
    base = datetime.now(TZ) if mode == "now" else when
    schedule_tweet_check(ctx.application.job_queue, chat_id, tid, base + timedelta(minutes=3))
    resumo = "Publicando agora no X" if mode == "now" else f"Tweet agendado no X para {fmt(when)}"
    await say(ctx, chat_id, f"Feito. {resumo} pelo Buffer.\n{cost_lines(db.cost_split('tweet', tid))}")


def schedule_tweet_check(jq, chat_id: int, tid: int, at: datetime):
    jq.run_once(tweet_check_job, when=max(at, datetime.now(TZ) + timedelta(seconds=30)),
                data={"chat_id": chat_id, "tweet_id": tid, "attempt": 0}, name=f"tw-{tid}")


async def tweet_check_job(context: ContextTypes.DEFAULT_TYPE):
    d = context.job.data
    try:
        r = await publisher.verify_tweet(d["tweet_id"])
    except Exception as ex:
        log.warning("conferência do tweet %s falhou: %s", d["tweet_id"], ex)
        r = {"status": "desconhecido"}
    if r["status"] == "sent":
        db.update_tweet(d["tweet_id"], buffer={**db.tweet(d["tweet_id"])["buffer"], "verified": True})
        link = f" <a href=\"{e(r['link'])}\">ver</a>" if r.get("link") else ""
        await say(context, d["chat_id"], f"✅ Tweet publicado no X.{link}")
    elif r["status"] == "error":
        db.update_tweet(d["tweet_id"], status="failed")
        await say(context, d["chat_id"], f"⚠️ O tweet falhou no Buffer: {e(r.get('error') or 'sem detalhe')}",
                  Kb([[Btn("🔁 Tentar de novo", callback_data=f"twr:{d['tweet_id']}")]]))
    elif d["attempt"] < 6:
        context.job_queue.run_once(tweet_check_job, when=timedelta(minutes=5),
                                   data={**d, "attempt": d["attempt"] + 1}, name=f"tw-{d['tweet_id']}")


async def x_daily_job(ctx: ContextTypes.DEFAULT_TYPE):
    """Todo dia: completa a cota proporcional de tweets da semana (no máximo 3 por dia)."""
    if xarm.mode() == "off" or not cfg.allowed_chat_ids:
        return
    chat = db.resolve_chat(cfg.allowed_chat_ids[0])
    for _ in range(min(xarm.due_now(), 3)):
        try:
            await make_tweet(ctx, chat, xarm.seed_auto())
        except Exception as ex:
            log.error("tweet automático falhou:\n%s", traceback.format_exc())
            await say(ctx, chat, f"Não consegui preparar o tweet do dia.\n<code>{e(str(ex)[:400])}</code>")
            break


def x_text() -> str:
    st = xarm.settings()
    done = len(db.week_tweets(xarm.week_key()))
    lines = ["<b>Frente X (Twitter)</b>",
             f"Modo: <b>{e(xarm.MODES.get(st['mode'], st['mode']))}</b>",
             f"Tweets por semana: <b>{st['per_week']}</b> (esta semana: {done})",
             f"Linguagem: <b>{e(st['language'])}</b> · Tom: <b>{e(st['tone'])}</b>",
             f"Horários: {', '.join(cfg.x_slots)} · preparo diário às {cfg.x_time}", "",
             "Ligado: cada post aprovado gera um tweet de opinião, e eu completo a cota na semana. "
             "Só X: Instagram e LinkedIn ficam pausados. Todo tweet passa pelo Revisor e por você."]
    return "\n".join(lines)


def x_kb() -> Kb:
    st = xarm.settings()
    mark = lambda on, txt: f"● {txt}" if on else txt  # noqa: E731
    langs = [Btn(mark(st["language"] == x, x), callback_data=f"xs:lang:{i}") for i, x in enumerate(xarm.LANGUAGES)]
    tones = [Btn(mark(st["tone"] == x, x), callback_data=f"xs:tone:{i}") for i, x in enumerate(xarm.TONES)]
    return Kb([
        [Btn(mark(st["mode"] == k, t), callback_data=f"xs:mode:{k}") for k, t in
         (("off", "Desligado"), ("on", "Ligado"), ("only", "Só X"))],
        [Btn(mark(st["per_week"] == n, str(n)), callback_data=f"xs:n:{n}") for n in xarm.COUNTS],
        langs[:3], langs[3:] + [Btn("Outra linguagem", callback_data="xs:lang:x")],
        tones[:3], tones[3:] + [Btn("Outro tom", callback_data="xs:tone:x")],
        [Btn("🐦 Gerar um tweet agora", callback_data="xs:gen:1")]])


async def on_x_setting(update: Update, ctx: ContextTypes.DEFAULT_TYPE, field: str, value: str):
    q = update.callback_query
    chat_id = update.effective_chat.id
    if field == "gen":
        await q.edit_message_reply_markup(None)
        await say(ctx, chat_id, "Preparando um tweet.")
        background(ctx, chat_id, make_tweet(ctx, chat_id, xarm.seed_auto()), "escrever o tweet")
        return
    if field in ("lang", "tone") and value == "x":
        db.set_awaiting(chat_id, "x_language" if field == "lang" else "x_tone")
        await ask(ctx, chat_id, "Descreva a linguagem (ex.: \"irônica, frases curtas, gírias de tech\")." if field == "lang"
                  else "Descreva o tom (ex.: \"contrarian, provocador, sem ser agressivo\").",
                  "Linguagem" if field == "lang" else "Tom")
        return
    if field == "mode":
        xarm.set_value("mode", value)
    elif field == "n":
        xarm.set_value("tweets_per_week", int(value))
    elif field == "lang":
        xarm.set_value("language", xarm.LANGUAGES[int(value)])
    elif field == "tone":
        xarm.set_value("tone", xarm.TONES[int(value)])
    await q.edit_message_text(x_text(), parse_mode=ParseMode.HTML, reply_markup=x_kb())
    if field == "mode":
        msg = {"off": "Frente X desligada.",
               "on": "Frente X ligada, em paralelo com Instagram e LinkedIn.",
               "only": "Só X: Instagram e LinkedIn pausados (não pergunto posts na segunda)."}[value]
        await say(ctx, chat_id, msg + ("" if value == "off" else
                                       f" Vou preparar {xarm.settings()['per_week']} tweets por semana para você aprovar."))


async def cmd_x(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if allowed(update):
        await say(ctx, update.effective_chat.id, x_text(), x_kb())


async def cmd_tweet(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    chat_id = update.effective_chat.id
    brief = " ".join(ctx.args)
    if not brief:
        db.set_awaiting(chat_id, "tweet_request")
        await ask(ctx, chat_id, "Sobre o que é o tweet? Pode mandar o assunto ou um link.", "Assunto do tweet")
        return
    await say(ctx, chat_id, "Preparando o tweet.")
    background(ctx, chat_id, make_tweet(ctx, chat_id, xarm.seed_request(brief)), "escrever o tweet")


async def tweet_from_post(ctx, chat_id: int, post_id: int):
    """Frente X ligada: depois do OK no post, um tweet de opinião sobre o mesmo assunto."""
    if db.row("SELECT id FROM tweets WHERE post_id = ? AND status != 'discarded'", post_id):
        return
    await say(ctx, chat_id, "Frente X: preparando um tweet de opinião sobre este assunto.")
    await make_tweet(ctx, chat_id, xarm.seed_from_post(post_id))


# ---------------- conferência da publicação ----------------

def retry_kb(post_id: int) -> Kb:
    return Kb([[Btn("🔁 Tentar de novo o que falhou", callback_data=f"rp:{post_id}")],
               [Btn("✖️ Esquecer", callback_data=f"fg:{post_id}")]])


def check_time(out: dict, when: datetime, now: bool) -> datetime:
    """Alguns minutos depois do último item sair (stories saem 1 por minuto depois do carrossel)."""
    base = datetime.now(TZ) if now else when
    return base + timedelta(minutes=out.get("stories", 0) + 4)


def schedule_check(jq, chat_id: int, post_id: int, at: datetime, attempt: int = 0):
    jq.run_once(check_job, when=max(at, datetime.now(TZ) + timedelta(seconds=30)),
                data={"chat_id": chat_id, "post_id": post_id, "attempt": attempt}, name=f"check-{post_id}")


async def report(ctx, chat_id: int, post_id: int, res: list[dict], final: bool):
    failed = [r for r in res if r["status"] == "error"]
    pending = [r for r in res if r["status"] not in ("sent", "error")]
    links = [f"• {e(r['label'])}: <a href=\"{e(r['link'])}\">ver</a>" for r in res
             if r["status"] == "sent" and r["link"] and not r["label"].startswith("Story ")]
    stories_ok = sum(1 for r in res if r["label"].startswith("Story ") and r["status"] == "sent")
    lines = []
    if failed:
        lines.append("<b>⚠️ Parte da publicação falhou</b>")
        lines += [f"• {e(r['label'])}: {e(r['error'] or 'erro sem detalhe')}" for r in failed]
    elif pending:
        lines.append(f"<b>Publicação em andamento</b> ({len(res) - len(pending)} de {len(res)} já saíram)")
    else:
        lines.append("<b>✅ Publicado</b>")
    lines += links
    if stories_ok:
        lines.append(f"• Stories publicados: {stories_ok}")
    kb = retry_kb(post_id) if failed else None
    if final or failed or not pending:
        await say(ctx, chat_id, "\n".join(lines), kb)
    out = db.post(post_id)["metricool"]
    if failed:
        out["error_reported"] = True  # avisa uma vez; só volta a conferir após "Tentar de novo"
        db.update_post(post_id, metricool=out)
    elif not pending:
        out["verified"] = True
        db.update_post(post_id, metricool=out)


def needs_check(out: dict) -> bool:
    """Conferência ainda faz sentido: não confirmada, não descartada e falha ainda não avisada."""
    return not (out.get("verified") or out.get("dismissed") or out.get("error_reported"))


async def check_job(context: ContextTypes.DEFAULT_TYPE):
    d = context.job.data
    if not needs_check(db.post(d["post_id"])["metricool"]):
        return  # descartado com "Esquecer", já confirmado ou falha já avisada
    try:
        res = await publisher.verify(d["post_id"])
    except Exception as ex:
        log.warning("conferência do post %s falhou: %s", d["post_id"], ex)
        res = None
    pending = res is None or any(r["status"] not in ("sent", "error") for r in res)
    if pending and d["attempt"] < 6 and not any(r["status"] == "error" for r in res or []):
        schedule_check(context.job_queue, d["chat_id"], d["post_id"], datetime.now(TZ) + timedelta(minutes=5), d["attempt"] + 1)
        return
    if res:
        await report(context, d["chat_id"], d["post_id"], res, final=True)


async def reschedule_checks(app: Application):
    """Ao subir, retoma a conferência de publicações ainda não confirmadas (jobs não sobrevivem a deploy)."""
    if not cfg.allowed_chat_ids:
        return
    chat = db.resolve_chat(cfg.allowed_chat_ids[0])
    recent = datetime.now(TZ) - timedelta(hours=2)  # antes disso, já foi conferida antes do reinício
    posts = db.rows("SELECT id FROM posts WHERE status = 'published' ORDER BY id DESC LIMIT 10")
    for r in posts if cfg.publisher == "buffer" else []:
        out = db.post(r["id"])["metricool"]
        if not needs_check(out) or "when" not in out:
            continue
        at = check_time(out, datetime.fromisoformat(out["when"]), False)
        if at >= recent:
            schedule_check(app.job_queue, chat, r["id"], at)
    for r in db.rows("SELECT id FROM tweets WHERE status = 'published' ORDER BY id DESC LIMIT 20"):
        out = db.tweet(r["id"])["buffer"]
        if out.get("verified") or "when" not in out:
            continue
        at = datetime.fromisoformat(out["when"]) + timedelta(minutes=3)
        if at >= recent:
            schedule_tweet_check(app.job_queue, chat, r["id"], at)


async def verify_now(ctx, chat_id: int, post_id: int):
    await report(ctx, chat_id, post_id, await publisher.verify(post_id), final=True)


async def retry_publish(ctx, chat_id: int, post_id: int):
    res = await publisher.verify(post_id)
    labels = [r["label"] for r in res if r["status"] == "error"]
    if not labels:
        await say(ctx, chat_id, "Nada falhou nesta publicação.")
        return
    await say(ctx, chat_id, f"Tentando de novo: {e(', '.join(labels))}.")
    failed = [x for x in await publisher.retry_failed(post_id, labels) if x.get("error")]
    out = db.post(post_id)["metricool"]
    at = datetime.now(TZ) + timedelta(minutes=3)
    if out.get("when") and not out.get("now"):  # ainda agendado: confere depois do horário
        at = max(at, check_time(out, datetime.fromisoformat(out["when"]), False))
    schedule_check(ctx.application.job_queue, chat_id, post_id, at)
    if failed:
        await say(ctx, chat_id, "Ainda não entrou no Buffer:\n" + "\n".join(
            f"• {e(x['label'])}: {e(x['error'][:200])}" for x in failed), retry_kb(post_id))
        return
    await say(ctx, chat_id, "Reenviado ao Buffer. Confiro depois que sair e aviso aqui.")


# ---------------- handlers ----------------

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        await update.message.reply_text(
            f"Este chat não está autorizado. Chat ID: {update.effective_chat.id}\n"
            "Adicione esse número em TELEGRAM_ALLOWED_CHAT_IDS no .env e reinicie o agente.")
        return
    await say(ctx, update.effective_chat.id, HELP)


async def cmd_semana(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if allowed(update):
        await ask_week(ctx, update.effective_chat.id)


async def cmd_novopost(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    brief = " ".join(ctx.args)
    if xarm.mode() == "only":  # só X: pedido de post vira tweet
        if not brief:
            db.set_awaiting(update.effective_chat.id, "tweet_request")
            await ask(ctx, update.effective_chat.id, "Modo só X. Sobre o que é o tweet?", "Assunto do tweet")
            return
        background(ctx, update.effective_chat.id, make_tweet(ctx, update.effective_chat.id, xarm.seed_request(brief)),
                   "escrever o tweet")
        return
    if not brief:
        db.set_awaiting(update.effective_chat.id, "request")
        await ask(ctx, update.effective_chat.id, "Sobre o que é o post? Pode mandar o assunto, um link ou um briefing.",
                  "Assunto do post")
        return
    background(ctx, update.effective_chat.id,
               run_research(ctx, update.effective_chat.id, week_id=None, slots=1, request=brief, label_prefix="Proposta"),
               "apurar o pedido")


async def cmd_pesquisar(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    focus = " ".join(ctx.args) or None
    w = db.get_or_create_week(week_start())
    if focus:
        db.update_week(w["id"], direction=focus)
    slots = max((w["n_posts"] or 1) - db.week_published_count(w["id"]), 1)
    background(ctx, update.effective_chat.id,
               run_research(ctx, update.effective_chat.id, week_id=w["id"], slots=slots, direction=focus),
               "pesquisar temas")


async def cmd_pendentes(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Reenvia, com os botões, tudo que espera resposta: temas, posts e tweets (ex.: se uma mensagem se perdeu)."""
    if not allowed(update):
        return
    chat_id = update.effective_chat.id
    since = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
    # 'changes' na última versão: o ajuste falhou no meio (versões até a 1.4 deixavam o post assim)
    review = db.rows("SELECT id FROM posts p WHERE status IN ('review', 'changes') AND id = "
                     "(SELECT MAX(id) FROM posts WHERE topic_id = p.topic_id) ORDER BY id")
    approved = db.rows("SELECT id FROM posts p WHERE status = 'approved' AND id = "
                       "(SELECT MAX(id) FROM posts WHERE topic_id = p.topic_id) ORDER BY id")
    # Temas da última semana sem resposta, ou aprovados cuja criação não terminou
    topics = db.rows("SELECT id, status FROM topics t WHERE status IN ('proposed', 'approved') AND created_at >= ? "
                     "AND NOT EXISTS (SELECT 1 FROM posts WHERE topic_id = t.id) ORDER BY id", since)
    tweets = db.rows("SELECT id, status FROM tweets WHERE status IN ('review', 'approved') AND created_at >= ? "
                     "ORDER BY id", since)
    working = [x for x in BUSY if not x.startswith("tweet-of:")]
    review, approved = ([r for r in rs if f"post:{r['id']}" not in BUSY] for rs in (review, approved))
    topics = [t for t in topics if f"topic:{t['id']}" not in BUSY]
    tweets = [t for t in tweets if f"tweet:{t['id']}" not in BUSY]
    if working:
        await say(ctx, chat_id, f"Em andamento agora: {len(working)}. Aviso quando terminar.")
    if not (review or approved or topics or tweets):
        if not working:
            await say(ctx, chat_id, "Nada pendente.")
        return
    for t in topics:
        label = "Tema para aprovação" if t["status"] == "proposed" else "Tema aprovado, falta criar o post"
        await say(ctx, chat_id, topic_text(db.topic(t["id"]), label), topic_kb(t["id"]))
    for r in review:
        background(ctx, chat_id, send_preview(ctx, chat_id, r["id"]), "reenviar a prévia")
    for r in approved:
        await ask_when(ctx, chat_id, r["id"])
    for t in tweets:
        tw = db.tweet(t["id"])
        await say(ctx, chat_id, tweet_text(tw) if t["status"] == "review" else
                  f"Tweet aprovado, falta o horário:\n\n{e(tw['text'])}",
                  tweet_kb(t["id"]) if t["status"] == "review" else tweet_when_kb(t["id"]))


async def cmd_cancelar(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if allowed(update):
        await stop_all(ctx, update.effective_chat.id)


async def cmd_calendario(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Agendados e vagas livres dos próximos 14 dias, e quantos itens esperam aprovação."""
    if not allowed(update):
        return
    now = datetime.now(TZ)
    end = now + timedelta(days=14)
    items: list[tuple[datetime, str]] = []
    for r in db.rows("SELECT t.title, p.metricool AS reg FROM posts p JOIN topics t ON t.id = p.topic_id "
                     "WHERE p.status = 'published' ORDER BY p.id DESC LIMIT 60"):
        items.append((json.loads(r["reg"] or "{}").get("when"), f"📌 {e(r['title'])}"))
    for r in db.rows("SELECT text, buffer AS reg FROM tweets WHERE status = 'published' ORDER BY id DESC LIMIT 60"):
        items.append((json.loads(r["reg"] or "{}").get("when"), f"🐦 {e(r['text'][:70])}"))
    items = [(datetime.fromisoformat(w).astimezone(TZ), text) for w, text in items if w]
    if xarm.mode() != "only":
        slot = publisher.next_slot(now)
        while slot <= end:
            items.append((slot, "<i>vaga livre</i>"))
            slot = publisher.next_slot(slot)
    lines = ["<b>Calendário · próximos 14 dias</b>"]
    lines += [f"{fmt(w)} · {text}" for w, text in sorted(items) if now <= w <= end] or ["Nada agendado."]
    # só o mais novo de cada tema: as versões anteriores não contam
    n = db.row("SELECT COUNT(*) AS n FROM posts p WHERE status IN ('review', 'approved') AND id = "
               "(SELECT MAX(id) FROM posts WHERE topic_id = p.topic_id)")["n"]
    if n:
        lines.append(f"\nEsperando você: {n} post{'s' if n > 1 else ''}. Veja em /pendentes.")
    await say(ctx, update.effective_chat.id, "\n".join(lines))


async def send_results(ctx, chat_id: int):
    try:
        await metrics.sync()
    except Exception as ex:  # Buffer fora: mostra os números já guardados
        log.warning("métricas do Buffer: %s", ex)
    rk = metrics.ranking()
    if not rk:
        await say(ctx, chat_id, "Ainda não há resultados: os números aparecem 3 dias depois de cada post sair.")
        return
    names = {"reactions": "curtidas", "comments": "comentários", "shares": "compart.", "reposts": "repostagens",
             "saves": "salvos", "reach": "alcance", "impressions": "impressões"}
    lines = ["<b>O que rendeu mais</b>", "<i>1,0× = a média da marca. Salvar, compartilhar e comentar pesam mais.</i>"]
    for i, x in enumerate(rk[:10], 1):
        score = f"{x['score']:.1f}".replace(".", ",")
        lines.append(f"\n{i}. <b>{e(x['title'])}</b> · {score}×")
        lines += [f"{net}: " + " · ".join(f"{int(v[k])} {name}" for k, name in names.items() if v.get(k))
                  for net, v in x["numbers"].items() if any(v.get(k) for k in names)]
    if len(rk) < metrics.MIN_POSTS:
        lines.append(f"\nCom {metrics.MIN_POSTS} posts medidos, isso passa a orientar a pesquisa de temas.")
    await say(ctx, chat_id, "\n".join(lines))


async def cmd_resultados(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    if cfg.publisher != "buffer":
        await say(ctx, update.effective_chat.id, "Os resultados vêm do Buffer. No Metricool, veja no próprio painel.")
        return
    background(ctx, update.effective_chat.id, send_results(ctx, update.effective_chat.id), "buscar os resultados")


async def cmd_verificar(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Confere agora, no Buffer, se o último post publicado saiu em todas as redes."""
    if not allowed(update):
        return
    if cfg.publisher != "buffer":
        await say(ctx, update.effective_chat.id, "A conferência automática funciona só com o Buffer. "
                                                 "No Metricool, confira no planejador.")
        return
    r = db.row("SELECT id FROM posts WHERE status = 'published' ORDER BY id DESC LIMIT 1")
    if not r:
        await say(ctx, update.effective_chat.id, "Nenhum post publicado ainda.")
        return
    background(ctx, update.effective_chat.id, verify_now(ctx, update.effective_chat.id, r["id"]), "conferir a publicação")


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return
    w = db.get_or_create_week(week_start())
    ts = db.week_topics(w["id"])
    lines = [f"Versão {updates.INSTALLED}", f"<b>Semana de {w['week_start']}</b>", f"Posts pedidos: {w['n_posts'] or 'ainda não definido'}",
             f"Publicados/aprovados: {db.week_published_count(w['id'])}", f"Situação: {w['status']}",
             f"Custo na semana: {costs.split_line(db.split_since(w['week_start']))}"]
    if not cfg.anthropic_api_key:
        lines.append("Revisor e Agent Vídeo: desligados (falta ANTHROPIC_API_KEY)")
    elif claude.problem():
        lines.append(e(claude.notice()))
    else:
        lines.append(f"Revisor ({e(cfg.reviewer)}) e Agent Vídeo ({e(cfg.video_mode)}): prontos")
    xs = xarm.settings()
    if xarm.mode() != "off":
        lines.append(f"Frente X: {e(xarm.MODES[xarm.mode()])} · {len(db.week_tweets(xarm.week_key()))} de "
                     f"{xs['per_week']} tweets na semana")
    for net in ("instagram", "linkedin"):
        rot = layouts.rotation(net)
        if len(rot) > 1 and (net == "instagram" or "linkedin" in cfg.networks):
            nxt = layouts.assign().get(net)
            names = " → ".join(layouts.get(net, x)["name"] for x in rot)
            lines.append(f"Layouts {'Instagram' if net == 'instagram' else 'LinkedIn'}: {e(names)} · próximo: "
                         f"{e(layouts.get(net, nxt)['name'])}")
    lines.append(f"Fotos: {e(photos.source())}")
    if w["direction"]:
        lines.append(f"Direcionamento: {e(w['direction'])}")
    lines += [f"• {e(t['title'])} ({t['status']})" for t in ts if t["status"] not in ("backlog", "deleted")]
    await say(ctx, update.effective_chat.id, "\n".join(lines))


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not allowed(update):
        await q.answer("Não autorizado.")
        return
    try:
        await q.answer()
    except NetworkError as ex:  # clique antigo ou rede ruim: só o "relógio" do botão falhou, o pedido vale
        log.warning("resposta ao clique falhou: %s", ex)
    chat_id = update.effective_chat.id
    kind, *args = q.data.split(":")
    if kind == "xs":  # configurações do X: o cartão é atualizado no lugar
        await on_x_setting(update, ctx, args[0], args[1])
        return
    kb = q.message.reply_markup if q.message else None  # volta junto com o aviso, se a tarefa falhar
    try:
        await q.edit_message_reply_markup(None)  # evita clique duplo
    except BadRequest:  # os botões já tinham saído: é o segundo clique
        raise
    except NetworkError as ex:  # a trava (BUSY) segura uma repetição
        log.warning("botões não saíram da mensagem: %s", ex)
    if kind in ("dc", "dk", "dx"):
        tid = int(args[0])
        if f"topic:{tid}" in BUSY:
            await say(ctx, chat_id, "Já estou cuidando desse post. Aviso aqui quando terminar.")
        elif db.topic(tid)["status"] == "deleted":
            await say(ctx, chat_id, GONE)
        else:
            await on_draft_button(ctx, chat_id, kind, tid)
        return
    if kind in ("ok", "adj", "cp", "cd", "lay", "ph", "up", "cv", "bk", "pub", "when", "at"):
        if f"post:{args[0]}" in BUSY:
            await say(ctx, chat_id, "Já estou cuidando desse post. Aviso aqui quando terminar.")
            return
        if await closed(ctx, chat_id, int(args[0])):
            return
        db.keep_draft(db.post(int(args[0]))["topic_id"])
    if kind in ("ap", "md", "rj", "dr"):
        if f"topic:{args[0]}" in BUSY or db.row("SELECT id FROM posts WHERE topic_id = ?", int(args[0])):
            await say(ctx, chat_id, "Esse tema já virou post (ou está virando). Use /pendentes para ver a prévia.")
            return
        if db.topic(int(args[0]))["status"] == "deleted":
            await say(ctx, chat_id, GONE)
            return
        db.keep_draft(int(args[0]))
    if kind in ("tw", "twp", "tww", "twat", "twr") and db.tweet(int(args[0]))["status"] in ("published", "discarded"):
        await say(ctx, chat_id, "Esse tweet já foi enviado ou descartado.")
        return

    if kind == "n":
        n = int(args[0])
        w = db.get_or_create_week(week_start())
        db.update_week(w["id"], n_posts=n, status="researching" if n else "done")
        if n == 0:
            await say(ctx, chat_id, "Combinado, sem posts esta semana. Pedidos avulsos continuam valendo: /novopost.")
            return
        await say(ctx, chat_id, f"Combinado, {n} post{'s' if n > 1 else ''}. Quer indicar algum tema? Pode ser um "
                                "direcionamento geral ou um conteúdo específico, com título e link.",
                  Kb([[Btn("🧭 Indicar um tema", callback_data=f"tm:{w['id']}:y"),
                       Btn("🔎 Pode pesquisar", callback_data=f"tm:{w['id']}:n")]]))

    elif kind == "tm":
        week_id, choice = int(args[0]), args[1]
        if choice == "y":
            db.set_awaiting(chat_id, "theme", week_id)
            await ask(ctx, chat_id, "Qual tema? Três formatos:\n"
                                    "• geral: um assunto ou ângulo para a semana (vira o foco da pesquisa)\n"
                                    "• específico: \"Título do conteúdo · https://...\" (página ou vídeo do YouTube)\n"
                                    "• texto de referência colado aqui\n"
                                    "Com link, vídeo ou texto, uso só essas referências.", "Tema, link ou texto")
        else:
            w = db.row("SELECT * FROM weeks WHERE id = ?", week_id)
            background(ctx, chat_id, run_research(ctx, chat_id, week_id=week_id, slots=max(w["n_posts"] or 1, 1),
                                                  direction=w["direction"]), "pesquisar temas", kb)

    elif kind == "ap":
        tid = int(args[0])
        db.set_topic_status(tid, "approved")
        paid = [(k, g.NAME) for k, g in photos.PAID.items() if g.enabled()]
        if paid:  # pago: a escolha é do humano, post a post
            names = " ou ".join(n for _, n in paid)
            await say(ctx, chat_id, f"Tema aprovado. <b>Gero as imagens e a capa animada deste post com {names} "
                                    f"ou sigo com o free?</b>\n{names}: fotos geradas para o conteúdo e capa em vídeo "
                                    "(consome créditos da sua conta). Free: fotos grátis do Pexels ou da marca e a "
                                    "animação do Agent Vídeo.",
                      Kb([[Btn(f"{GEN_ICON[k]} Gerar com {n}", callback_data=f"md:{tid}:{k}") for k, n in paid],
                          [Btn("🆓 Seguir com o free", callback_data=f"md:{tid}:free")]]))
            return
        background(ctx, chat_id, create_post(ctx, chat_id, tid), "criar o post", kb, f"topic:{tid}")

    elif kind == "md":
        media = args[1] if args[1] in photos.PAID else "free"
        background(ctx, chat_id, create_post(ctx, chat_id, int(args[0]), media), "criar o post", kb, f"topic:{args[0]}")

    elif kind == "rj":
        t = db.topic(int(args[0]))
        db.set_topic_status(t["id"], "rejected")
        await say(ctx, chat_id, "Certo, buscando outra ideia.")
        background(ctx, chat_id, propose_replacement(ctx, chat_id, t), "buscar outra ideia", kb)

    elif kind == "dr":
        db.set_awaiting(chat_id, "direction", int(args[0]))
        await ask(ctx, chat_id, "Qual direção devo seguir? Ex.: \"foca em agentes para atendimento\", "
                                "\"quero algo sobre custo de IA\", \"algo mais ligado a educação corporativa\".",
                  "Direção da pesquisa")

    elif kind == "adj":
        db.set_awaiting(chat_id, "revision", int(args[0]))
        tip = (" Para mexer só na peça do LinkedIn, comece com \"no LinkedIn\"."
               if layouts.enabled("linkedin") and "linkedin" in cfg.networks else "")
        if gen := photos.PAID.get(db.post(int(args[0]))["content"].get("_media")):
            tip += f" Pedir outra foto gera de novo no {gen.NAME} e gasta créditos."
        await ask(ctx, chat_id, "O que ajusto? Pode falar de texto, slides específicos, dados, legenda ou foto." + tip,
                  "Ajustes no post")

    elif kind == "ok":
        db.update_post(int(args[0]), status="approved")
        await ask_when(ctx, chat_id, int(args[0]))
        if xarm.mode() == "on":
            background(ctx, chat_id, tweet_from_post(ctx, chat_id, int(args[0])), "escrever o tweet do post",
                       lock=f"tweet-of:{args[0]}")

    elif kind == "cp":
        background(ctx, chat_id, regen_captions(ctx, chat_id, int(args[0])), "escrever outra legenda", kb, f"post:{args[0]}")

    elif kind == "lay":
        pid, c = int(args[0]), db.post(int(args[0]))["content"]
        nxt = content.next_layout(c)
        gen = photos.PAID.get(c.get("_media"))
        if len(args) == 1 and gen and nxt and nxt["image"] != "none":
            spent = (c.get(f"_{c['_media']}") or {}).get(gen.SPENT)
            await say(ctx, chat_id, f"O próximo layout ({e(nxt['name'])}) usa foto, e este post está no {gen.NAME}: a troca gera "
                                    "fotos e capa animada de novo e <b>gasta créditos</b>" +
                                    (f" (até agora foram {gen.spent(spent)})." if spent else "."),
                      Kb([[Btn(f"{GEN_ICON[c['_media']]} Gerar de novo no {gen.NAME}", callback_data=f"lay:{pid}:rw")],
                          [Btn("🆓 Trocar com foto grátis", callback_data=f"lay:{pid}:free")],
                          [Btn("↩️ Deixar como está", callback_data=f"bk:{pid}")]]))
            return
        await say(ctx, chat_id, "Trocando o layout (mesmo texto).")
        background(ctx, chat_id, rerender(ctx, chat_id, pid, "layout", "free" if args[1:] == ["free"] else None),
                   "trocar o layout", kb, f"post:{pid}")

    elif kind == "bk":
        await say(ctx, chat_id, "Certo, o post fica como está.", post_kb(int(args[0]), db.post(int(args[0]))["content"]))

    elif kind == "up":
        db.set_awaiting(chat_id, "cover", int(args[0]))
        await ask(ctx, chat_id, "Mande a foto da capa. Como arquivo ela chega sem perder qualidade; JPG ou PNG, "
                                "na vertical, com pelo menos 1080 px de largura.", "Anexe a foto")

    elif kind == "cv":
        path = photo_path(int(args[0]), args[1])
        if not path.exists():
            await say(ctx, chat_id, "Não achei mais essa foto. Mande de novo.")
            return
        background(ctx, chat_id, use_photo(ctx, chat_id, int(args[0]), path), "usar a sua foto", kb, f"post:{args[0]}")

    elif kind == "ph":
        await say(ctx, chat_id, "Trocando a foto da capa (mesmo texto).")
        background(ctx, chat_id, rerender(ctx, chat_id, int(args[0]), "foto"), "trocar a foto", kb, f"post:{args[0]}")

    elif kind == "cd":
        db.set_awaiting(chat_id, "caption", int(args[0]))
        await ask(ctx, chat_id, "Como quer a legenda? Ex.: \"mais curta\", \"abre com o dado de custo\", "
                                "\"tom mais leve\", \"chamada para o diagnóstico\".", "Direção da legenda")

    elif kind == "tw":
        tid, action = int(args[0]), args[1]
        t = db.tweet(tid)
        if action == "ok":
            db.update_tweet(tid, status="approved")
            await say(ctx, chat_id, "Tweet aprovado. <b>Posto agora ou agendo?</b>", tweet_when_kb(tid))
        elif action == "new":
            seed = t["payload"].get("seed") or xarm.seed_auto()
            background(ctx, chat_id, make_tweet(ctx, chat_id, seed, avoid=t["text"], replaces=tid),
                       "escrever outro tweet", kb, f"tweet:{tid}")
        elif action == "dir":
            db.set_awaiting(chat_id, "tweet_dir", tid)
            await ask(ctx, chat_id, "Qual direção para o tweet? Ex.: \"mais ácido\", \"puxa para custo\", "
                                    "\"discorda do hype\", \"fala com founders\".", "Direção do tweet")
        else:
            db.update_tweet(tid, status="discarded")
            await say(ctx, chat_id, "Tweet descartado.")

    elif kind == "twp":
        background(ctx, chat_id, do_publish_tweet(ctx, chat_id, int(args[0]), args[1]), "publicar o tweet", kb,
                   f"tweet:{args[0]}", cancel=False)

    elif kind == "tww":
        db.set_awaiting(chat_id, "tweet_when", int(args[0]))
        await ask(ctx, chat_id, "Para quando? Ex.: \"hoje 18h\", \"amanhã 9h\", \"sexta 12:30\".", "Dia e horário")

    elif kind == "twat":
        when = datetime.fromtimestamp(int(args[1]), TZ)
        background(ctx, chat_id, do_publish_tweet(ctx, chat_id, int(args[0]), "at", when), "agendar o tweet", kb,
                   f"tweet:{args[0]}", cancel=False)

    elif kind == "twr":
        background(ctx, chat_id, do_publish_tweet(ctx, chat_id, int(args[0]), "now"), "publicar o tweet", kb,
                   f"tweet:{args[0]}", cancel=False)

    elif kind == "when":
        db.set_awaiting(chat_id, "schedule", int(args[0]))
        await ask(ctx, chat_id, "Para quando? Ex.: \"quinta às 18h\", \"amanhã 9h\", \"15/10 12:30\".",
                  "Dia e horário")

    elif kind == "pub":
        background(ctx, chat_id, do_publish(ctx, chat_id, int(args[0]), args[1]), "publicar", kb,
                   f"post:{args[0]}", cancel=False)

    elif kind == "fg":
        out = db.post(int(args[0]))["metricool"]
        out["dismissed"] = True
        db.update_post(int(args[0]), metricool=out)
        await say(ctx, chat_id, "Combinado, não vou mais avisar sobre esse post.")

    elif kind == "rp":
        background(ctx, chat_id, retry_publish(ctx, chat_id, int(args[0])), "tentar publicar de novo", kb,
                   f"post:{args[0]}", cancel=False)

    elif kind == "at":
        when = datetime.fromtimestamp(int(args[1]), TZ)
        background(ctx, chat_id, do_publish(ctx, chat_id, int(args[0]), "at", when), "agendar", kb,
                   f"post:{args[0]}", cancel=False)


MAX_FILE = 20 * 1024 * 1024  # limite do Telegram para um bot baixar arquivo


def for_me(update: Update, ctx, text: str) -> bool:
    """Em grupo, só conversa com quem responde a uma mensagem do bot ou o menciona; o resto é ignorado."""
    if update.effective_chat.type not in ("group", "supergroup"):
        return True
    reply = update.message.reply_to_message
    to_bot = bool(reply and reply.from_user and reply.from_user.id == ctx.bot.id)
    return to_bot or f"@{ctx.bot.username}".lower() in text.lower()


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    # em grupo, "parar" vale sem responder ao bot enquanto ele trabalha
    if allowed(update) and (for_me(update, ctx, text) or (STOP.fullmatch(text) and busy_in(update.effective_chat.id))):
        await handle_text(ctx, update.effective_chat.id, text.replace(f"@{ctx.bot.username}", "").strip())


async def on_voice(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Mensagem de voz ou áudio: transcreve, mostra o que entendeu e segue como se fosse texto."""
    msg = update.message
    if not allowed(update) or not for_me(update, ctx, msg.caption or ""):
        return
    chat_id, audio = update.effective_chat.id, msg.voice or msg.audio or msg.video_note
    if (audio.file_size or 0) > MAX_FILE:
        await say(ctx, chat_id, "Esse áudio passa de 20 MB, o limite do Telegram. Mande em partes menores.")
        return
    # nota de voz é sempre OGG/Opus, vídeo redondo é MP4, e os dois vêm sem nome
    name = getattr(audio, "file_name", None) or ("voz.ogg" if msg.voice or msg.audio else "voz.mp4")
    file = await retry(audio.get_file)
    meter = costs.Meter()
    costs.current.set(meter)
    secs = audio.duration if isinstance(audio.duration, int) else int(audio.duration.total_seconds())
    text = await llm.transcribe(bytes(await file.download_as_bytearray()), name, secs)
    db.add_cost("voice", msg.message_id, meter.as_dict())
    if not text:
        await say(ctx, chat_id, "Não entendi o áudio. Pode repetir ou escrever?")
        return
    await say(ctx, chat_id, f"Entendi: <i>{e(text)}</i>")
    await handle_text(ctx, chat_id, text, voice=True)


async def on_video(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Vídeo enviado como arquivo: transcreve e usa como referência do post."""
    msg = update.message
    if not allowed(update) or not for_me(update, ctx, msg.caption or ""):
        return
    chat_id, vid = update.effective_chat.id, msg.video or msg.document
    if (vid.file_size or 0) > MAX_FILE:
        await say(ctx, chat_id, "Esse vídeo passa de 20 MB, o limite do Telegram para bots. Mande o link (YouTube serve), "
                                "um trecho menor ou só o áudio.")
        return
    await say(ctx, chat_id, "Assistindo ao vídeo para entender o assunto.")
    background(ctx, chat_id, video_reference(ctx, chat_id, vid, (msg.caption or "").replace(f"@{ctx.bot.username}", "").strip(),
                                             msg.message_id), "apurar o vídeo")


async def video_reference(ctx, chat_id: int, vid, caption: str, msg_id: int):
    file = await retry(vid.get_file)
    data = bytes(await file.download_as_bytearray())
    audio, secs = await asyncio.to_thread(video.audio_track, data)
    text = ""
    if audio:
        meter = costs.Meter()
        costs.current.set(meter)
        text = await llm.transcribe(audio, "video.mp3", secs)
        db.add_cost("voice", msg_id, meter.as_dict())
    if not text:
        await say(ctx, chat_id, "Não encontrei fala nesse vídeo. Me diga em texto qual é o assunto do post.")
        return
    if db.awaiting(chat_id)[0] not in ("request", "theme", "tweet_request"):
        db.set_awaiting(chat_id, "tweet_request" if xarm.mode() == "only" else "request")
    await handle_text(ctx, chat_id, f"{caption}{research.VIDEO_MARK}{text}")


def photo_path(post_id: int, msg_id: int | str) -> Path:
    return Path(db.post(post_id)["render_dir"]) / "photos" / f"enviada-{msg_id}.jpg"


async def on_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Foto para a capa: do post que pediu ("Enviar foto") ou, sem pedido, do último em aprovação (confirma antes)."""
    msg = update.message
    if not allowed(update) or not for_me(update, ctx, msg.caption or ""):
        return
    chat_id = update.effective_chat.id
    awaiting, ref = db.awaiting(chat_id)
    asked = awaiting == "cover"
    if not asked:
        r = db.row("SELECT id FROM posts p WHERE status = 'review' AND id = "
                   "(SELECT MAX(id) FROM posts WHERE topic_id = p.topic_id) ORDER BY id DESC LIMIT 1")
        if not r:
            await say(ctx, chat_id, "Uso fotos na capa de um post em aprovação, e agora não há nenhum. "
                                    "Peça o post com /novopost e mande a foto quando a prévia chegar.")
            return
        ref = r["id"]
    elif await closed(ctx, chat_id, ref):
        db.set_awaiting(chat_id, None)
        return
    src = msg.document or msg.photo[-1]
    if (src.file_size or 0) > MAX_FILE:
        await say(ctx, chat_id, "Essa foto passa de 20 MB, o limite do Telegram. Mande uma versão menor.")
        return
    from PIL import Image, ImageOps

    data = bytes(await (await retry(src.get_file)).download_as_bytearray())
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except Exception as ex:  # HEIC, arquivo corrompido ou grande demais para abrir
        log.warning("foto enviada não abriu: %s", ex)
        await say(ctx, chat_id, "Não consegui abrir essa imagem. Mande em JPG ou PNG.")
        return
    if min(img.size) < 600:
        await say(ctx, chat_id, f"Essa foto é pequena demais para a capa ({img.width} × {img.height} px). Mande uma maior.")
        return
    path = photo_path(ref, msg.message_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=95)
    if min(img.size) < 1080:
        await say(ctx, chat_id, f"A foto chegou com {img.width} × {img.height} px e pode perder nitidez na capa. "
                                "Se tiver a original, mande como arquivo.")
    if asked:
        db.set_awaiting(chat_id, None)
        background(ctx, chat_id, use_photo(ctx, chat_id, ref, path), "usar a sua foto",
                   post_kb(ref, db.post(ref)["content"]), f"post:{ref}")
        return
    title = db.topic(db.post(ref)["topic_id"])["title"]
    await say(ctx, chat_id, f"Uso esta foto na capa de <b>{e(title)}</b>?",
              Kb([[Btn("✅ Usar na capa", callback_data=f"cv:{ref}:{msg.message_id}")]]))


async def handle_text(ctx, chat_id: int, text: str, voice: bool = False):
    awaiting, ref = db.awaiting(chat_id)
    brief_of = lambda t: research.BRIEF_MARK + t if voice else t  # noqa: E731  áudio longo não é texto de referência
    intent = None
    # "para agora", respondendo ao horário, é um horário
    is_time = awaiting in ("schedule", "tweet_when") and text.lower().startswith("para ")
    if STOP.fullmatch(text) and not is_time and (awaiting or busy_in(chat_id)):
        await stop_all(ctx, chat_id)
        return
    if len(text) < 200 and busy_in(chat_id) and MAYBE_STOP.search(text):
        intent = await llm.structured(prompts.ROLE, prompts.INTENT.format(text=text), Intent, fast=True)
        if intent.kind == "stop":
            await stop_all(ctx, chat_id)
            return
    if awaiting == "cover":  # esperava a foto: o texto não a substitui
        await say(ctx, chat_id, "Estou esperando a foto da capa. Para desistir, /cancelar.")
        return
    db.set_awaiting(chat_id, None)

    if awaiting in ("schedule", "revision", "caption") and await closed(ctx, chat_id, ref):
        return
    if awaiting == "schedule":
        background(ctx, chat_id, parse_when(ctx, chat_id, ref, text), "entender o horário")
        return
    if awaiting == "revision":
        background(ctx, chat_id, revise_post(ctx, chat_id, ref, text), "ajustar o post", lock=f"post:{ref}")
        return
    if awaiting == "direction":
        old = db.topic(ref)
        db.set_topic_status(old["id"], "rejected")
        if old["origin"] == "request":  # o pedido original (assunto, link ou texto) continua valendo
            job = run_research(ctx, chat_id, week_id=old["week_id"], slots=1, label_prefix="Nova ideia",
                               request=f"{old['brief']}{research.DIRECTION_MARK}{text}")
        else:
            if old["week_id"]:
                db.update_week(old["week_id"], direction=text)
            job = run_research(ctx, chat_id, week_id=old["week_id"], slots=1, direction=text, label_prefix="Nova ideia")
        background(ctx, chat_id, job, "pesquisar com o direcionamento")
        return
    if awaiting == "request":
        background(ctx, chat_id, run_research(ctx, chat_id, week_id=None, slots=1, request=brief_of(text),
                                              label_prefix="Proposta"), "apurar o pedido")
        return
    if awaiting == "theme":
        background(ctx, chat_id, research_with_theme(ctx, chat_id, ref, brief_of(text)), "pesquisar o tema indicado")
        return
    if awaiting == "caption":
        background(ctx, chat_id, regen_captions(ctx, chat_id, ref, text), "reescrever a legenda", lock=f"post:{ref}")
        return
    if awaiting == "tweet_dir":
        t = db.tweet(ref)
        background(ctx, chat_id, make_tweet(ctx, chat_id, t["payload"].get("seed") or xarm.seed_auto(), direction=text,
                                            avoid=t["text"], replaces=ref), "reescrever o tweet", lock=f"tweet:{ref}")
        return
    if awaiting == "tweet_when":
        background(ctx, chat_id, parse_when(ctx, chat_id, ref, text, kind="tweet"), "entender o horário")
        return
    if awaiting == "tweet_request":
        background(ctx, chat_id, make_tweet(ctx, chat_id, xarm.seed_request(text)), "escrever o tweet")
        return
    if awaiting in ("x_language", "x_tone"):
        xarm.set_value("language" if awaiting == "x_language" else "tone", text[:120])
        await say(ctx, chat_id, x_text(), x_kb())
        return

    intent = intent or await llm.structured(prompts.ROLE, prompts.INTENT.format(text=text), Intent, fast=True)
    if intent.kind == "stop":
        await stop_all(ctx, chat_id)
    elif intent.kind == "new_post" and xarm.mode() == "only":
        background(ctx, chat_id, make_tweet(ctx, chat_id, xarm.seed_request(
            text if research.is_reference(brief_of(text)) else intent.brief)), "escrever o tweet")
    elif intent.kind == "new_post":
        # Com link, vídeo ou texto de referência, vale a mensagem inteira (o resumo perderia o material).
        brief = text if research.is_reference(brief_of(text)) else brief_of(intent.brief)
        background(ctx, chat_id, run_research(ctx, chat_id, week_id=None, slots=1, request=brief,
                                              label_prefix="Proposta"), "apurar o pedido")
    elif intent.kind == "direction":
        w = db.get_or_create_week(week_start())
        db.update_week(w["id"], direction=intent.brief)
        slots = max((w["n_posts"] or 1) - db.week_published_count(w["id"]), 1)
        background(ctx, chat_id, run_research(ctx, chat_id, week_id=w["id"], slots=slots, direction=intent.brief),
                   "pesquisar com o direcionamento")
    else:
        await say(ctx, chat_id, HELP)


async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE):
    """Falhas passageiras de rede do Telegram (Bad Gateway, timeout) viram aviso curto; o resto vai completo e avisa no chat."""
    err = ctx.error
    if isinstance(err, BadRequest) and "not modified" in str(err).lower():
        return  # clique duplo: os botões já tinham saído
    # BadRequest herda de NetworkError, mas é mensagem recusada, não instabilidade
    if isinstance(err, NetworkError) and not isinstance(err, BadRequest):
        log.warning("Telegram instável: %s", err)
        return
    log.error("erro não tratado", exc_info=err)
    if isinstance(update, Update) and allowed(update):
        try:
            await say(ctx, update.effective_chat.id, f"Não consegui concluir.\n<code>{e(str(err)[:600])}</code>\n"
                                                     "Tente de novo. Se for um post, use /pendentes.")
        except Exception:
            log.exception("aviso de erro não enviado")


async def upkeep_job(ctx: ContextTypes.DEFAULT_TYPE):
    """De madrugada: guarda as métricas dos posts e apaga peças antigas. Falha aqui não incomoda ninguém no chat."""
    for name, call in (("métricas", metrics.sync), ("limpeza", cleanup.run)):
        try:
            await call()
        except Exception as ex:
            log.warning("%s falhou: %s", name, ex)


async def update_job(ctx: ContextTypes.DEFAULT_TYPE):
    """Avisa uma vez por versão nova do kit."""
    try:
        found = await updates.newer()
    except Exception as ex:
        log.warning("conferência de versão falhou: %s", ex)
        return
    if not found or not cfg.allowed_chat_ids or db.get_setting("update_notified") == found[0]:
        return
    version, changes = found
    await say(ctx, db.resolve_chat(cfg.allowed_chat_ids[0]),
              f"<b>Versão nova do agente: {e(version)}</b> (a sua é a {e(updates.INSTALLED)})\n\n{e(changes)}\n\n"
              f"Para atualizar, quem cuida da instalação cola <a href=\"{updates.PROMPT_URL}\">este prompt</a> no "
              "Claude Code, na pasta da instalação. Não atualizo sozinho; aviso uma vez por versão.")
    db.set_setting("update_notified", version)


async def interrupted_job(ctx: ContextTypes.DEFAULT_TYPE):
    """Avisa o que o reinício derrubou. Não refaz sozinho: gastaria IA de novo e poderia publicar em dobro."""
    for chat_id, label, lock in ctx.job.data:
        text, kb = f"⚠️ Reiniciei e isto parou no meio: <b>{e(label)}</b>.\n", None
        if (lock or "").startswith("topic:"):
            text, kb = text + "O que já estava escrito ficou guardado.", draft_kb(int(lock.split(":")[1]), "dc", "dk", "dx")
        else:
            text += ("Temas e posts voltam com /pendentes; pesquisa, peça de novo. Se era uma publicação, confira a rede e a "
                     "fila antes de repetir.")
        try:
            await say(ctx, chat_id, text, kb)
        except Exception:
            log.exception("aviso de tarefa interrompida não enviado ao chat %s", chat_id)


async def on_startup(app: Application):
    lost = json.loads(db.get_setting("running") or "[]")
    save_running()
    if lost:
        app.job_queue.run_once(interrupted_job, when=5, name="interrupted", data=lost)
    for d in db.rows("SELECT topic_id, expires_at FROM drafts WHERE expires_at IS NOT NULL"):
        schedule_draft(app.job_queue, d["topic_id"], d["expires_at"])
    await reschedule_checks(app)
    if missed_week():
        log.info("a pergunta da semana não saiu (bot fora do ar no horário): enviando agora")
        app.job_queue.run_once(weekly_job, when=5, name="weekly-missed")


def build_app() -> Application:
    app = (Application.builder().token(cfg.telegram_token).concurrent_updates(True)
           # Padrões da biblioteca (5s de leitura, pool de 1 conexão) são curtos para enviar 18 imagens.
           .connect_timeout(20).read_timeout(60).write_timeout(60).media_write_timeout(180)
           .pool_timeout(30).connection_pool_size(16)
           # getUpdates com request próprio para o vigia saber quando o polling para (agent/watchdog.py)
           .get_updates_request(watchdog.PollingRequest(connect_timeout=20, read_timeout=30, pool_timeout=30))
           .post_init(on_startup)
           .build())
    app.add_handler(CommandHandler(["start", "ajuda", "help"], cmd_start))
    app.add_handler(CommandHandler("semana", cmd_semana))
    app.add_handler(CommandHandler("novopost", cmd_novopost))
    app.add_handler(CommandHandler("pesquisar", cmd_pesquisar))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("pendentes", cmd_pendentes))
    app.add_handler(CommandHandler("verificar", cmd_verificar))
    app.add_handler(CommandHandler("cancelar", cmd_cancelar))
    app.add_handler(CommandHandler("calendario", cmd_calendario))
    app.add_handler(CommandHandler("resultados", cmd_resultados))
    app.add_handler(CommandHandler("x", cmd_x))
    app.add_handler(CommandHandler("tweet", cmd_tweet))
    app.add_error_handler(on_error)
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO | filters.VIDEO_NOTE, on_voice))
    app.add_handler(MessageHandler(filters.VIDEO | filters.Document.VIDEO, on_video))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, on_photo))
    app.add_handler(MessageHandler(filters.StatusUpdate.MIGRATE, on_migrate))

    # O padrão descarta o que atrasar mais de 1 s (ex.: render pesado às 9h): roda assim que der
    jq = app.job_queue
    jq.scheduler.configure(**{**jq.scheduler_configuration, "job_defaults": {"misfire_grace_time": None, "coalesce": True}})
    h, m = map(int, cfg.weekly_time.split(":"))
    # No PTB, days vai de 0 = domingo a 6 = sábado; WEEKLY_DAY usa 0 = segunda.
    app.job_queue.run_daily(weekly_job, time=time(h, m, tzinfo=TZ), days=((cfg.weekly_day + 1) % 7,), name="weekly")
    xh, xm = map(int, cfg.x_time.split(":"))
    app.job_queue.run_daily(x_daily_job, time=time(xh, xm, tzinfo=TZ), name="x-daily")  # frente X: cota do dia
    app.job_queue.run_daily(upkeep_job, time=time(4, 30, tzinfo=TZ), name="upkeep")
    app.job_queue.run_daily(update_job, time=time(10, 0, tzinfo=TZ), name="update")
    return app
