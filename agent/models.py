"""Esquemas de saída estruturada do modelo. Sem valores default (modo strict da OpenAI)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# ---------------- pesquisa ----------------


class Source(BaseModel):
    name: str = Field(description="Veículo ou instituição, ex.: 'The Verge', 'OpenAI Blog'")
    url: str
    date: str | None = Field(description="Data de publicação, AAAA-MM-DD, se conhecida")


class DataPoint(BaseModel):
    fact: str = Field(description="Dado concreto e verificável, com número quando houver")
    source_url: str


class Scores(BaseModel):
    momentum: int = Field(description="0-10. Potencial viral: quanto o tema está gerando conversa, compartilhamento e engajamento AGORA")
    novelty: int = Field(description="0-10. Quão nova é a novidade: lançamento ou recurso dos últimos dias = 9-10; dado/pesquisa sem novidade de produto = 3-5")
    relevance: int = Field(description="0-10. Relevância para o público da marca")
    ownability: int = Field(description="0-10. Quanto a marca tem autoridade para falar e conectar com sua oferta")


class TopicProposal(BaseModel):
    title: str = Field(description="Nome curto do tema")
    headline: str = Field(description="Título provisório da capa, no tom da marca")
    angle: Literal["Novidade", "Aplicação prática", "Tendência", "Dados e pesquisa", "Mercado"] = Field(
        description="Tipo de post: novidade (lançamento/recurso novo), aplicação prática (como usar no dia a dia), "
                    "tendência (movimento de médio prazo no setor), dados e pesquisa, ou mercado")
    practical_uses: list[str] = Field(description="2 a 4 aplicações práticas concretas no dia a dia de trabalho (o que alguém faz com isso amanhã)")
    narrative: str = Field(description="Pegada narrativa: gancho, formato e tom do post, inspirados nas referências editoriais, na voz da marca")
    why_now: str = Field(description="Por que o tema importa agora (datas, pesquisas, volume, repercussão)")
    data_points: list[DataPoint] = Field(description="2 a 4 dados que sustentam o post")
    synopsis: str = Field(description="Sinopse do que o post vai trabalhar, 3 a 5 frases")
    outline: list[str] = Field(description="Roteiro slide a slide, 5 a 8 linhas")
    pillar: str = Field(description="Exatamente um dos pilares da marca listados no prompt")
    scores: Scores
    sources: list[Source] = Field(description="Fontes primárias para o humano conferir")


class ResearchResult(BaseModel):
    landscape: str = Field(description="Leitura geral do momento no tema da marca, 2 a 3 frases")
    candidates: list[TopicProposal]


class RefFact(BaseModel):
    fact: str = Field(description="Fato, número ou passo exatamente como a referência traz")
    public_source: str | None = Field(description="Instituição ou veículo público que a referência diz ser a origem do "
                                                  "dado; null se é só afirmação de quem fala")


class ReferenceDigest(BaseModel):
    subject: str = Field(description="O assunto de que a referência trata, sem citar vídeo, canal, autor ou marca promovida")
    context: str = Field(description="Contexto do que está sendo falado: situação, problema e a quem afeta, 3 a 6 frases")
    importance: str = Field(description="Por que isso importa e o que muda para quem lê, 2 a 4 frases")
    what_it_is: str = Field(description="O que é e como funciona, em linguagem simples, 3 a 6 frases")
    how_to_apply: list[str] = Field(description="3 a 8 passos ou aplicações concretas tirados da referência")
    facts: list[RefFact] = Field(description="Até 12 fatos úteis para o post, os mais fortes primeiro")
    promoted: list[str] = Field(description="Produtos, cursos, serviços, canais e pessoas que a referência divulga ou cita "
                                            "como dona do conteúdo (não entram no post)")


# ---------------- post ----------------


class Metric(BaseModel):
    value: str = Field(description="Ex.: '−29%', '3×', 'US$ 4 bi'")
    label: str


class Item(BaseModel):
    title: str
    text: str


class Bar(BaseModel):
    label: str
    value: float
    display: str = Field(description="Valor formatado para exibir, ex.: '165,6 mil'")
    highlight: bool


class Series(BaseModel):
    name: str
    values: list[float]
    highlight: bool


Layout = Literal["cover", "big_number", "metrics", "list", "statement", "bars", "line", "illustration", "cta"]


class Slide(BaseModel):
    layout: Layout
    title: str = Field(description="Display na capa/CTA, H2 nos demais. Uma ideia por slide")
    lead: str | None = Field(description="Frase de apoio, até ~140 caracteres")
    body: str | None = Field(description="Texto curto que acompanha o número/gráfico, até ~160 caracteres")
    big: str | None = Field(description="Número de destaque (layout big_number)")
    metrics: list[Metric] | None = Field(description="2 ou 3 métricas (layout metrics)")
    items: list[Item] | None = Field(description="3 ou 4 itens (layout list)")
    bars: list[Bar] | None = Field(description="3 a 6 barras (layout bars)")
    series: list[Series] | None = Field(description="1 ou 2 séries com os mesmos pontos (layout line)")
    x_labels: list[str] | None = Field(description="Rótulos do eixo X: primeiro e último (layout line)")
    visual_brief: str | None = Field(description="Layout illustration: o que o diagrama mostra (elementos, relações, fluxo), em 2 a 4 frases")
    visual_labels: list[str] | None = Field(description="Layout illustration: rótulos exatos dentro do diagrama, até 6, no máximo 3 palavras cada")
    source: str | None = Field(description="Fonte do dado exibida no rodapé, ex.: 'Fonte: Veículo, 2026.'")


class PostContent(BaseModel):
    slug: str = Field(description="kebab-case, sem acento, ex.: 'tema-do-post'")
    slides: list[Slide]
    caption_instagram: str
    caption_linkedin: str
    alt_text: str = Field(description="Texto alternativo da capa")
    photo_mood: str = Field(description="Descrição curta da atmosfera fotográfica nórdica desejada para capa e CTA")
    photo_queries: list[str] = Field(description="2 ou 3 buscas EM INGLÊS para banco de fotos (2 a 5 palavras cada) que "
                                                 "achem uma foto real para a capa: a cena humana ou o ambiente do "
                                                 "assunto, sem clichê literal (nada de robô para IA, cifrão para dinheiro)")


class LinkedInPage(BaseModel):
    title: str = Field(description="Título da página, até ~60 caracteres")
    text: str = Field(description="Texto da página, 1 a 3 frases, até ~260 caracteres")
    big: str | None = Field(description="Número de destaque curto, só se houver dado com fonte ('3×', '−29%')")
    source: str | None = Field(description="'Fonte: Veículo, ano.' quando a página tem número")


class ChartItem(BaseModel):
    label: str = Field(description="Nome do item, até ~22 caracteres")
    value: float = Field(description="Valor numérico (mesma unidade de todos os itens)")
    display: str = Field(description="Valor formatado para exibir, ex.: '82%', 'US$ 4 bi', '3×'")
    note: str = Field(description="Leitura curta do valor, até ~32 caracteres, ex.: '82% já usam no trabalho'")


class LinkedInChart(BaseModel):
    max_value: float = Field(description="Valor do fim do eixo (100 para porcentagem; senão um pouco acima do maior item)")
    items: list[ChartItem] = Field(description="3 a 6 itens comparáveis, do maior para o menor")
    source: str = Field(description="'Fonte: Veículo, ano.'")


class LinkedInPiece(BaseModel):
    chart: LinkedInChart | None = Field(description="Gráfico comparativo com números do post (só no layout infográfico; "
                                                    "null se não houver 3 ou mais números comparáveis com fonte)")
    headline: str = Field(description="Título da peça, até ~70 caracteres, pode quebrar com \n")
    subhead: str = Field(description="Frase de apoio, até ~140 caracteres")
    pages: list[LinkedInPage] = Field(description="3 a 5 páginas no documento; na peça única, só 1 (o dado ou insight principal)")
    closing: str = Field(description="Fechamento: convite à conversa com a marca, até ~80 caracteres")


class Fixes(BaseModel):
    content: PostContent


class Intent(BaseModel):
    kind: Literal["new_post", "direction", "stop", "other"]
    brief: str = Field(description="Briefing limpo extraído da mensagem")


class ScheduleParse(BaseModel):
    ok: bool = Field(description="false se a mensagem não indica um dia/horário compreensível")
    datetime_local: str | None = Field(description="AAAA-MM-DDTHH:MM no fuso informado")


class CriterionScore(BaseModel):
    criterion: str
    score: int = Field(description="0-10")
    note: str = Field(description="O que está bom ou o que falta, em uma frase")


class EditorialReview(BaseModel):
    scores: list[CriterionScore]
    issues: list[str] = Field(description="Problemas concretos encontrados, slide a slide")
    approved: bool = Field(description="true só se TODOS os critérios tiverem nota 8 ou mais")
    content: PostContent = Field(description="Versão revisada do post (igual à original se approved=true)")


class Captions(BaseModel):
    caption_instagram: str
    caption_linkedin: str
