# Versões

Para atualizar uma instalação existente: [UPDATE.md](UPDATE.md) (em resumo, `./scripts/update.sh`).

## 1.6.0 · 2026-12-28

**Vídeo longo sem travar, referência só como contexto, Higgsfield, parar por mensagem e fim dos microlabels.**

Novidades
- **Higgsfield** (opcional, pago), além do Runway: com `HIGGSFIELD_API_KEY`, aprovar um tema mostra também
  [Gerar com Higgsfield] (fotos geradas e capa animada). O gasto aparece na prévia.
- **Pare por mensagem**: no meio de uma pesquisa ou criação, escreva "parar", "cancela", "pausa", "esquece"... e o agente
  interrompe tudo. Depois pergunta: [Manter rascunho (30 min)] ou [Excluir do banco]. O rascunho continua de onde parou, sem
  escrever de novo; passado o prazo, sai do banco. Publicação que já começou segue até o fim.
- **Vídeo como arquivo**: mande o próprio vídeo (até 20 MB) ou um vídeo redondo; o agente transcreve e usa como referência.

Mudanças
- **Referência é matéria-prima**: vídeo, link ou texto enviado não é citado nem creditado no post. O conteúdo explica o
  assunto: contexto, por que importa, o que é e como aplicar. O que a referência divulga fica de fora, a não ser que você
  peça um post sobre isso. A fonte dela aparece só para você, no Telegram.
- **Sem microlabels** em carrossel, stories, peça única e PDF do LinkedIn: saem contador, "arraste", rótulo acima do título,
  etiqueta e rodapé pequeno. Vale também para os layouts próprios da marca (`.micro`, `.eyebrow`, `.kicker`, `.tag`).

Sem timeout
- Vídeo longo é lido inteiro uma vez e vira um resumo; a transcrição não acompanha mais cada etapa.
- Tarefa de mais de 2 minutos mostra que está andando, em uma mensagem que se atualiza e some no fim.
- Prévia em imagens leves; se o álbum não passar, vai foto a foto. Converter imagens não trava mais o bot.
- Clique em botão antigo ou com rede ruim não se perde. Servidor lento não derruba mais o render.
- Reinício no meio (um deploy, por exemplo) avisa o que parou e oferece continuar.

Depois de atualizar: nada obrigatório. Variáveis novas, todas opcionais: `HIGGSFIELD_API_KEY`, `HIGGSFIELD_IMAGE_MODEL` e
`HIGGSFIELD_VIDEO_MODEL`. Se a marca tem layouts próprios (`brands/<slug>/layouts`), veja as amostras: os microlabels somem.

## 1.5.0 · 2026-12-22

**Aprende com os resultados, aceita voz e foto, e cerca de 38 correções.** Inclui a 1.4.1.

Novidades
- **Aprende com o que rendeu**: guarda por dia as métricas dos posts no Buffer e, com 4 posts medidos, usa o que
  funcionou (e o que não) na pesquisa de temas. Veja em `/resultados`.
- **Mensagem de voz** em qualquer resposta ou pedido: o agente transcreve, mostra o que entendeu e segue.
- **Foto sua na capa**: botão [Enviar foto] na prévia, ou mande a foto com um post em aprovação.
- **Até 5 posts por semana**: se passar das vagas de `POST_SLOTS`, entram outros dias na mesma hora.
  `/calendario` mostra os agendados e as vagas dos próximos 14 dias.
- **`/cancelar`**: para a pesquisa ou criação em curso e a pergunta em aberto (publicação em curso não para).
- **Runway**: "Trocar layout" avisa antes de gastar créditos de novo e oferece seguir com foto grátis.
- **Aviso de versão nova** no Telegram, uma vez por versão, com o que mudou. `/status` mostra a versão instalada.
- **Pergunta da semana recuperada** se o bot estava fora do ar no horário.
- **Limpeza automática**: peças de posts encerrados há mais de 90 dias saem do volume e do Supabase
  (`RETENTION_DAYS`; 0 desliga). Posts pendentes ou agendados e a cópia final (`ARCHIVE_DIR`) ficam.
- Versões fixas das bibliotecas em `requirements.txt` e testes automáticos no GitHub do kit.

Correções principais
- Publicação: falha em uma parte não duplica o post, só o que faltou é refeito, no horário certo; dois posts não caem
  na mesma vaga; clique duplo não publica duas vezes; a conferência acha posts em canais cheios.
- Telegram: textos longos não são recusados; o erro devolve os botões; `/pendentes` mostra temas, posts e tweets; a
  pergunta de segunda não é pulada; ajuste que falha não some com o post.
- Criação: encurtar o texto mantém o layout; "Direcionar" mantém o pedido original; falha de foto, Runway, vídeo ou
  de uma fonte de pesquisa não derruba o post.
- Instalação: `update.sh --push` envia depois de um conflito resolvido; nomes de marca com aspas; `check_setup` mostra
  todos os serviços.

Depois de atualizar: nada obrigatório. Variáveis novas, todas opcionais: `RETENTION_DAYS` (90) e
`OPENAI_TRANSCRIBE_MODEL` (`gpt-transcribe`). **Quer guardar as peças antigas no Supabase? Defina
`RETENTION_DAYS=0` antes de atualizar**: a primeira limpeza roda às 4h30 do dia seguinte.

## 1.4.1 · 2026-12-22

- Dockerfile instala `libatomic1`: sem ela, o build falha no `playwright install`.
- Timeout do Telegram na subida não derruba mais o bot (`bootstrap_retries=-1`).
- Mensagem recusada pelo Telegram e falhas internas avisam no chat, em vez de sair no log como instabilidade.

## 1.4.0 · 2026-10-19

**LinkedIn em infográfico e setup de layouts.**

- Layouts novos do LinkedIn: `infografico` (1 imagem com chamada, título grande, régua de acento e gráfico
  comparativo com legenda) e `infografico-doc` (PDF com essa capa e, depois, as páginas de detalhe). O
  gráfico usa só números do post com fonte; sem 3 números comparáveis, a capa destaca o dado principal.
  Cores das séries em `[visual] chart_colors` (opcional). Novo padrão do LinkedIn no modelo de marca.
- **`./run.sh layouts [<slug>]`**: escolhe os layouts padrão do Instagram e do LinkedIn e a fonte das fotos,
  com perguntas (ou flags `--instagram`, `--linkedin`, `--photos`), e grava no `brand.toml` sem mexer nos
  layouts próprios da marca. O `update.sh` oferece esse passo para marca que ainda não escolheu e agora
  mostra todas as versões entre a instalada e a nova.
- `PROMPT_ATUALIZACAO.md`: prompt pronto para atualizar uma instalação com o Claude Code.

Depois de atualizar: `./run.sh layouts <slug>` (o `update.sh` pergunta) e `render_sample --all-layouts --linkedin`.

## 1.3.0 · 2026-10-19

**Conector Runway (opcional, pago).** Com `RUNWAY_API_KEY`, a cada tema aprovado o bot pergunta:
[Gerar com Runway] ou [Seguir com o free].

- Runway: fotos de capa e CTA geradas para o conteúdo (`gen4_image`, 3:4, ampliadas 2× com o upscale do
  Runway) e **capa animada**: o vídeo do Runway (`gen4_turbo`, 5 s) com a camada de texto da capa por
  cima, como vídeo no carrossel do Instagram. Layout da vez sem foto: vai o próximo com foto.
- Créditos do Runway na prévia e no custo do post ("Runway"); versões que mantêm a foto reaproveitam o
  vídeo, sem gastar de novo.
- Sem crédito ou com falha, a parte que falhou sai no free (fotos do Pexels/da marca, capa em imagem), com
  aviso na prévia. `check_setup` mostra o saldo de créditos; teste novo `tests.test_runway`.

Depois de atualizar: opcional. Para ligar, `./scripts/set_secrets.sh agent RUNWAY_API_KEY` (chave em
dev.runwayml.com, com créditos). Sem a chave nada muda.

## 1.2.0 · 2026-10-15

**Layouts em rodízio, LinkedIn com peça própria e fotos da web.** Spec: `docs/spec-1.2-layouts-e-imagens.md`.

- **Instagram com 3 layouts em rodízio** (`[instagram] rotation`): cada post usa o layout seguinte, para o
  feed não ficar com capas iguais. Os layouts da empresa são feitos no setup a partir das referências dela
  (`brands/<slug>/layouts/`, guia em `brands/_template/layouts/README.md`); o kit traz 3 prontos
  (`foto-cheia`, `tipografico`, `split`). Quem escreve o post sabe qual capa vem.
- **LinkedIn com peça própria** (`[linkedin] rotation`): documento PDF mais denso, imagem única com o
  insight principal ou só texto, escritos a partir do mesmo tema e dos mesmos fatos. O Revisor confere
  também essa peça. "Pedir ajustes" que começa com "no LinkedIn" refaz só ela.
- **Fotos grátis em alta resolução** (`PEXELS_API_KEY`, `[photos]`): busca no Pexels a partir de buscas
  que o próprio post sugere, filtra resolução e repetição, e o Claude Sonnet escolhe por visão (custo
  "Fotos" na prévia, cerca de US$ 0,01 a 0,03). Sem foto boa: biblioteca da marca e, por último, o
  próximo layout sem foto, com aviso. Créditos dos fotógrafos na prévia.
- Telegram: **[Trocar layout]** e **[Outra foto]** na prévia (só re-renderizam, sem custo de texto), a
  peça do LinkedIn na prévia, e o rodízio no `/status`.
- `check_brand` confere os layouts; `check_setup` testa a chave do Pexels; `render_sample --all-layouts`
  gera uma amostra por layout; teste novo `tests.test_layouts`.

Depois de atualizar: nada é obrigatório. Marca sem `[instagram]`/`[linkedin]` continua igual (uma capa
só e o carrossel em PDF no LinkedIn). Para ligar: copie os blocos `[instagram]`, `[linkedin]` e
`[photos]` de `brands/_template/brand.toml` para o seu `brand.toml` e, se quiser as fotos da web,
`./scripts/set_secrets.sh agent PEXELS_API_KEY` (chave grátis em pexels.com/api).

## 1.1.3 · 2026-10-11

- Documentação: cada empresa sobe o agente na **própria** plataforma de backend (Railway, Render, Fly.io,
  VPS ou outra), sem usar a conta ou o projeto de outra empresa. Railway continua como exemplo. Nenhum
  código mudou, então não precisa atualizar a instalação só por causa desta versão.

## 1.1.2 · 2026-10-11

- **Anthropic sem crédito (ou fora do ar) nunca para o post.** O post, a pesquisa e os tweets seguem
  normalmente, só sem Revisor e sem Agent Vídeo, e o Telegram avisa na prévia, no cartão do tweet,
  depois da pesquisa e no `/status` ("API Anthropic sem crédito: ... recarregue em Plans & Billing").
  Qualquer falha inesperada do cliente Claude também cai nesse caminho.
- Regra de fonte nas legendas por marca (`prompts.CAPTIONS_CITE_SOURCES`; no kit, legendas sem fonte).
- `PROMPT_INSTALACAO.md`: prompt pronto para instalar o agente numa empresa nova com o Claude Code.

## 1.1.1 · 2026-10-11

- `update.sh` roda de qualquer pasta da instalação e também direto do GitHub, para quem ainda não tem o
  script: `zsh <(curl -fsSL https://raw.githubusercontent.com/OSLOAISTUDIO/social-media-agent-kit/main/scripts/update.sh) --push`.
  Se os testes dos agentes falharem, não envia ao GitHub (a versão nova fica no commit local para conferir).
- Pedido livre com link, vídeo ou texto de referência usa a mensagem inteira (o resumo perdia o link).
- Mensagens de aprovação e publicação respeitam `PUBLISH_NETWORKS` (LinkedIn opcional).

## 1.1.0 · 2026-10-11

**Agent Revisor (Claude Sonnet 5.5).** Confere cada etapa antes de ela chegar ao humano, com no
máximo 1 pedido de alteração por etapa:
- otimiza o pedido ou direcionamento antes da pesquisa;
- classifica os temas pesquisados: dentro do tema-macro? o que a pesquisa diz está mesmo nas fontes
  (ele abre os links)? aprova, ajusta uma vez ou descarta (descartados vão para o fim da fila);
- revisa a ideia de como o post vai ser montado (o ajuste vira orientação obrigatória da escrita);
- revisa o post pronto, texto e peças renderizadas;
- revisa legendas novas e tweets.
Se o Claude não estiver configurado ou falhar, o fluxo segue sem o revisor.

**Custo por agente no Telegram.** A prévia e a confirmação da publicação mostram o custo do post
dividido entre OpenAI, Revisor e Agent Vídeo, com o gasto do Revisor em destaque.

**Botões de legenda.** Na prévia do post: "Outra legenda" e "Direcionar legenda" (os slides não mudam).

**Agent Vídeo (Claude Opus 5.5).** Decide, post a post, se um slide animado explica melhor o
conteúdo (fluxo, processo, antes e depois, números crescendo). Quando sim, escreve a animação nas
cores e fontes da marca, o slide entra logo depois da ilustração e vai como vídeo MP4 no carrossel
do Instagram; LinkedIn (PDF) e stories usam o quadro final. `VIDEO_MODE=auto|off|always`.

**Frente X (Twitter).** Tweets de opinião forte, mais autônomos, em paralelo com Instagram e LinkedIn:
- `/x` no Telegram: Desligado, Ligado ou Só X (Instagram e LinkedIn pausados), tweets por semana,
  linguagem e tom (com opção de texto livre);
- ligado: cada post aprovado gera um tweet sobre o assunto, e o agente completa a cota semanal
  sozinho, um pouco por dia, a partir dos temas pesquisados na semana;
- todo tweet passa pelo Revisor e pela aprovação: Aprovar, Outro tweet, Direcionar, Descartar; depois
  postar agora, próximo horário do X ou dia e horário livres; publicação pelo canal do X no Buffer;
- `/tweet <assunto>` pede um tweet na hora.

**Também nesta versão**
- Vigia do polling do Telegram: se o bot fica 10 minutos sem resposta, o processo reinicia sozinho.
- Pesos do ranking voltam a favorecer potencial viral e novidade (0,40 / 0,25 / 0,20 / 0,15) e os
  prompts voltam a priorizar lançamentos e novidades com aplicação prática.
- O modelo de marca volta com consultas e comunidades de marketing e vendas como ponto de partida
  (junto com o tema-macro do setup); o post de amostra dos testes volta a ser o de agentes de IA
  (só como exemplo de estrutura).
- `set_secrets.sh` aceita chaves específicas: `./scripts/set_secrets.sh agent ANTHROPIC_API_KEY`.

**Variáveis novas**
| Variável | Obrigatória | Padrão |
|---|---|---|
| `ANTHROPIC_API_KEY` | para Revisor e Agent Vídeo | (vazia: os dois ficam desligados) |
| `REVIEWER`, `REVIEWER_MODEL`, `REVIEWER_EFFORT` | não | `on`, `claude-sonnet-5-5`, `medium` |
| `VIDEO_MODE`, `VIDEO_MODEL`, `VIDEO_EFFORT`, `VIDEO_SECONDS` | não | `auto`, `claude-opus-5-5`, `high`, `8` |
| `X_MODE`, `X_TWEETS_PER_WEEK`, `X_LANGUAGE`, `X_TONE` | não | `off`, `5`, `direta`, `opinião forte` (o `/x` muda) |
| `X_TIME`, `X_SLOTS`, `X_MAX_CHARS`, `BUFFER_X_CHANNEL_ID` | não | `11:00`, `12:30,18:30`, `280`, descoberto sozinho |

**Depois de atualizar**
1. `./scripts/set_secrets.sh agent ANTHROPIC_API_KEY` (chave em platform.claude.com).
2. Para usar o X: conectar o perfil do X no Buffer (o plano grátis comporta 3 canais) e ligar no `/x`.
3. Banco de dados: as tabelas novas são criadas sozinhas na primeira subida.

## 1.0.0 · 2026-10-10

Primeira versão pública do kit: motor + pacotes de marca, tema indicado na pergunta da semana,
leitura de links e vídeos do YouTube (só as referências enviadas), pesquisa configurável, legendas
sem fonte (fontes só no Telegram), opções visuais por marca.
