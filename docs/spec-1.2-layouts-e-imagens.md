# Spec 1.2 · Layouts por rede e imagens da web

Status: implementada na **1.2.0** (ver seção 8) · base: 1.1.3

## Objetivo

1. **Instagram**: 3 layouts de post (a diferença principal é a capa), alternados em rodízio, para o
   feed não virar uma "paisagem" de capas iguais. Cada empresa envia os seus 3 layouts no setup.
2. **LinkedIn**: formato próprio, que não reaproveita as artes do Instagram. A empresa também
   envia as referências no setup.
3. **Imagens da web**: o agente busca fotos gratuitas em alta resolução que combinem com o
   conteúdo, só quando o layout da vez usa foto (há layouts sem imagem real).

## Como é hoje (para situar)

- Um único template (`agent/render/templates/post.html.j2`) gera feed 4:5, stories 9:16 e o PDF
  vetorial. A capa varia só por `visual.cover_photo` (foto ou fundo sólido).
- O LinkedIn recebe **o mesmo carrossel** do Instagram, em PDF (`publisher.py`, `LINKEDIN_FORMAT`).
- Fotos vêm só de `brands/<slug>/assets/photos/` (`renderer.pick_photos`, evitando as 6 últimas).
  Sem fotos, capa e CTA saem em fundo sólido.

---

## 1. Layouts do Instagram em rodízio

### 1.1 O que é um layout

Um layout é um **conjunto visual nomeado** com:

| Campo | O que define |
|---|---|
| `id` | nome curto (`a`, `b`, `c` ou livre: `foto-cheia`, `tipografico`, `split`) |
| capa | template da capa (obrigatório): é onde a diferença aparece no grid do perfil |
| interno (opcional) | variação dos slides de conteúdo (ex.: fundo invertido). Sem ele, usa o interno padrão |
| `image` | `photo` (foto real), `illustration` (gpt-image-2 no estilo da marca) ou `none` (só tipografia/cor) |
| `image_area` | onde a imagem entra: `full` (sangrada), `half` (metade), `frame` (moldura/recorte) |
| `photo_query_hint` (opcional) | como a marca quer as fotos nesse layout (ex.: "pessoas trabalhando, luz natural, sem rostos de frente") |

Os 3 layouts precisam funcionar em **4:5 (feed)** e **9:16 (stories)**; o PDF segue o 4:5.

### 1.2 Onde ficam no pacote de marca

```
brands/<slug>/
  layouts/
    instagram/
      a/ cover.html.j2        capa (obrigatório)
         slide.html.j2        interno (opcional)
         ref/                 referências que a empresa enviou (png, jpg, pdf), só documentação
      b/ ...
      c/ ...
    linkedin/
      ... (ver seção 2)
```

`brand.toml`:

```toml
[instagram]
rotation = ["a", "b", "c"]          # ordem do rodízio (1 a N layouts; 3 é o recomendado)

[[instagram.layouts]]
id = "a"
image = "photo"
image_area = "full"
photo_query_hint = "ambientes reais do setor, luz natural"

[[instagram.layouts]]
id = "b"
image = "none"

[[instagram.layouts]]
id = "c"
image = "photo"
image_area = "half"
```

Os templates recebem as mesmas variáveis de hoje (`v` com as cores, fontes, logo, `slide`, `story`,
`photo_cover`...) e herdam o CSS base, então usam os tokens da marca em vez de cores fixas.

### 1.3 Das referências ao template (no setup)

O agente **não** interpreta imagens de referência a cada post: isso seria caro e instável. A
conversão acontece uma vez, na instalação:

1. `new_brand.sh` (e o `PROMPT_INSTALACAO.md`) pede **3 referências de capa** do Instagram e
   **as referências do LinkedIn** (seção 2), com uma frase sobre cada uma ("foto cheia com título
   embaixo", "só texto grande no fundo da marca"...). Guarda tudo em `layouts/<rede>/<id>/ref/`.
2. Quem instala (Claude Code) escreve `cover.html.j2` de cada layout a partir da referência,
   usando os tokens da marca, e preenche `[[instagram.layouts]]`.
3. `python tests/render_sample.py --brand <slug> --all-layouts` gera a capa de cada layout em 4:5
   e 9:16, lado a lado com a referência, para aprovar o visual antes de subir.
4. Sem referência enviada, o kit oferece **3 layouts prontos** (`kit:foto-cheia`,
   `kit:tipografico`, `kit:split`) que a empresa pode usar como estão.

### 1.4 Regra do rodízio

- O layout é escolhido **na criação do post** e salvo em `content["layout_set"]`.
- Próximo layout = o seguinte ao do **último post publicado** (não ao do último criado). Post
  descartado ou refeito não consome a vez. Guardado em `settings` (`ig_last_layout`).
- Nunca dois posts seguidos com o mesmo layout, inclusive posts avulsos (`/novopost`).
- O conteúdo também influencia: se o layout da vez é `photo` e a busca não acha foto boa
  (seção 3), cai para o próximo layout `none`/`illustration` do rodízio e avisa na prévia.
  O rodízio continua a partir do layout realmente usado.
- O modelo de texto recebe o layout da vez antes de escrever, para ajustar o tamanho do título à
  capa (ex.: layout tipográfico aguenta título maior; foto cheia pede título curto).

### 1.5 Telegram

- Prévia mostra: `Layout B (tipográfico) · próximo: C`.
- Novo botão **[Trocar layout]** na prévia: re-renderiza com o próximo layout do rodízio, sem
  reescrever o texto (só ajusta a capa se o título estourar).
- `/status` mostra o rodízio e o próximo layout.

---

## 2. Formato próprio do LinkedIn

### 2.1 Por que separar

Hoje o LinkedIn recebe o carrossel do Instagram em PDF. A proposta é o LinkedIn ter **artes
próprias**, no padrão que a empresa usa lá, a partir do **mesmo tema e conteúdo** aprovado.

### 2.2 Tipos de post suportados

| `format` | Peça | Quando faz sentido |
|---|---|---|
| `document` | PDF com N páginas no layout LinkedIn da marca (padrão 1080×1350 ou 1200×1500) | conteúdo em etapas, guias |
| `single` | 1 imagem (1200×1500 ou 1200×627) + texto longo | opinião, dado único, notícia |
| `text` | só texto (sem arte) | posts de opinião do founder |

A empresa envia de 1 a 3 refs; com mais de uma, alterna em rodízio, com a mesma regra da seção 1.4.

```toml
[linkedin]
rotation = ["doc", "single"]

[[linkedin.layouts]]
id = "doc"
format = "document"
size = "1080x1350"
image = "none"

[[linkedin.layouts]]
id = "single"
format = "single"
size = "1200x1500"
image = "photo"
image_area = "full"
```

Templates em `layouts/linkedin/<id>/` (`page.html.j2` para document, `single.html.j2` para single).

### 2.3 Conteúdo

- O post do LinkedIn é gerado **depois** do carrossel aprovado no tema, numa chamada própria:
  recebe o conteúdo do Instagram e devolve as páginas/a peça no schema do layout LinkedIn
  (menos slides, mais densidade, tom mais executivo). A legenda continua `caption_linkedin`.
- `single` usa o insight principal do post: um título, um dado ou uma frase, e a legenda carrega o
  argumento.
- O Revisor confere também a peça do LinkedIn (mesmo pedido único de ajuste).

### 2.4 Telegram e publicação

- A prévia mostra as duas peças separadas: **Instagram** (carrossel + stories) e **LinkedIn**.
- Aprovação continua única (`[Aprovar post]`), mas `[Pedir ajustes]` aceita "só no LinkedIn".
- `publisher.py`: o LinkedIn passa a usar `render["linkedin"]` (PDF, imagem ou nada). Sem
  `[linkedin]` no `brand.toml`, mantém o comportamento atual (carrossel do Instagram em PDF).

---

## 3. Busca de imagens gratuitas em alta resolução

### 3.1 Quando roda

Só para slides cujo layout tem `image = "photo"`: capa, CTA ou a peça `single` do LinkedIn. Layouts
`none` não buscam nada; `illustration` continua com o gpt-image-2.

### 3.2 Fontes

| Fonte | Licença | Observação |
|---|---|---|
| **Pexels API** (principal) | uso comercial livre, sem atribuição obrigatória | chave grátis, 200 req/h |
| **Unsplash API** (secundária) | uso comercial livre | chave grátis (50 req/h em demo); diretrizes da API pedem crédito ao fotógrafo e disparar o `download_location` |
| Pixabay API (opcional) | uso comercial livre | baixar a imagem (não usar link direto) |

Fora do escopo: Openverse, Wikimedia e Google Imagens (licenças misturadas ou sem garantia).
Novas variáveis no `.env`: `PEXELS_API_KEY`, `UNSPLASH_ACCESS_KEY`, `PIXABAY_API_KEY` (opcional).
Sem nenhuma chave, o recurso fica desligado e vale a biblioteca da marca.

### 3.3 Fluxo

1. **Consulta**: o modelo de texto gera 2 a 3 buscas **em inglês** a partir do título, do tema e
   do `photo_query_hint` do layout + `visual.photo_mood` da marca. Evita termos literais que viram
   clichê (ex.: "inteligência artificial" → não "robô", e sim a cena humana do assunto).
2. **Coleta**: até 15 candidatas por fonte, já filtradas por:
   - orientação compatível com a área (`full` em 4:5 pede retrato);
   - resolução mínima: lado menor **≥ 2160 px** para `full` (render em 2×), ≥ 1400 px para `half`;
   - não usada nos últimos 30 posts da marca (`db`, por id da fonte).
3. **Escolha**: o Claude Sonnet (já usado pelo Revisor) recebe as miniaturas e escolhe a melhor por
   aderência ao conteúdo, ao `photo_mood` e à área de texto livre (onde entra o título). Devolve
   também o ponto focal para o `object-position` do recorte.
4. **Download** da versão original para `render_dir/photos/`, com metadados em
   `content["_photo_credits"]` (fonte, autor, URL, licença).
5. **Fallback**: sem candidata boa → biblioteca `assets/photos/` da marca → layout sem foto
   (seção 1.4).

Configuração por marca:

```toml
[photos]
source = "search_then_library"   # search | library | search_then_library
avoid = ["stock com aperto de mão", "pessoas sorrindo para a câmera"]
```

### 3.4 Telegram

- A prévia mostra a foto escolhida com a fonte e o autor.
- Novo botão **[Outra foto]**: pega a próxima candidata já coletada (sem nova busca, custo zero).
- `Pedir ajustes` com "foto"/"imagem" no texto já refaz a escolha (comportamento atual em
  `content.py`, agora apontando para a busca).
- Crédito: não entra na legenda por padrão (`photos.credit_in_caption = false`); fica nos
  metadados e no `/status`. A marca pode ligar.

### 3.5 Custo

Busca nas APIs: grátis. Escolha por visão: 1 chamada Sonnet com ~15 miniaturas, estimada em
US$ 0,01 a 0,03 por post. Entra no custo por agente da prévia como "Fotos".

---

## 4. Mudanças por arquivo

| Arquivo | Mudança |
|---|---|
| `agent/config.py` | lê `[instagram]`, `[linkedin]`, `[photos]`; carrega templates de `brands/<slug>/layouts` com fallback para os do kit |
| `agent/render/renderer.py` | `render()` recebe o layout; renderiza IG (feed, stories, PDF) e, à parte, a peça LinkedIn |
| `agent/render/templates/` | capa e interno viram blocos substituíveis; 3 layouts prontos do kit |
| `agent/layouts.py` (novo) | rodízio (próximo layout, fallback quando falta foto) |
| `agent/photos.py` (novo) | consultas, clientes Pexels/Unsplash/Pixabay, filtro, escolha por visão, download, créditos |
| `agent/content.py` | escolhe layout antes da escrita; gera a peça LinkedIn; troca `pick_photos` por `photos.find` |
| `agent/prompts.py` / `models.py` | layout da vez no prompt; schema da peça LinkedIn |
| `agent/reviewer.py` | revisa também a peça LinkedIn |
| `agent/bot.py` | botões [Trocar layout] e [Outra foto]; prévia em duas partes; `/status` |
| `agent/publisher.py` | LinkedIn publica `document`, `single` ou `text` |
| `agent/db.py` | `posts.layout`, `posts.photo_ids` (migração com `ALTER TABLE ... ADD COLUMN`) |
| `scripts/new_brand.sh`, `PROMPT_INSTALACAO.md`, `ONBOARDING.md` | pedem as refs de IG e LinkedIn e explicam a conversão em template |
| `scripts/check_brand.py` | valida layouts declarados × templates existentes e chaves de foto |
| `tests/` | rodízio, fallback sem foto, render de cada layout do kit em 4:5/9:16, escolha de foto com API mockada |
| `CHANGELOG.md`, `UPDATE.md`, `VERSION` | 1.2.0 |

## 5. Compatibilidade

- Marca sem `[instagram]`: 1 layout (`padrao`), o atual. Nada muda visualmente.
- Marca sem `[linkedin]`: LinkedIn segue recebendo o carrossel em PDF.
- Sem chaves de banco de imagem: só a biblioteca da marca, como hoje.
- `update.sh` não precisa de passo manual; a migração do banco é automática.

## 6. Critérios de aceite

- [ ] 3 posts seguidos aprovados saem com capas A, B, C; o 4º volta para A.
- [ ] Post descartado não avança o rodízio; `/novopost` respeita o rodízio.
- [ ] Layout `none` nunca dispara busca de foto.
- [ ] Foto escolhida tem lado menor ≥ 2160 px em `full` e não repete nos últimos 30 posts.
- [ ] Sem foto adequada, o post sai no próximo layout sem foto e a prévia avisa.
- [ ] LinkedIn publica a peça própria (document ou single), não o carrossel do Instagram.
- [ ] [Trocar layout] e [Outra foto] não geram custo de texto.
- [ ] Marca 1.1.x atualizada para 1.2.0 sem mexer no `brand.toml` continua igual.

## 7. Suposições e pontos em aberto

- **LinkedIn** (confirmado): artes próprias, que não seguem os moldes do Instagram.
- **Refs → template no setup**, não interpretadas a cada post (custo e consistência). Se a ideia
  era a empresa trocar layouts sozinha depois, falta um comando `/layouts` para enviar refs pelo
  Telegram (fora desta versão).
- **"Principalmente a capa"**: o interno é opcional por layout; o padrão é só a capa mudar.
- **Unsplash**: conferir nas diretrizes atuais da API se baixar e recompor a foto numa arte é
  aceito sem hotlink; se não for, fica só Pexels (+ Pixabay).
- Stories seguem o layout da vez do feed (sem rodízio próprio).

## 8. Como ficou na implementação (1.2.0)

Status: **implementada**. Diferenças em relação ao texto acima:

- **Unsplash e Pixabay ficaram de fora.** As diretrizes atuais da API do Unsplash exigem hotlink em
  todo uso e vetam uso automatizado; uma foto composta numa arte publicada não fica em hotlink. O
  Pixabay grátis entrega no máximo 1280 px, abaixo do mínimo de 2160 px. Fonte única: Pexels.
- **Buscas de foto saem do próprio post** (campo `photo_queries` do modelo de texto), sem chamada extra.
- **Interno do layout é um `style.css`** opcional (não um `slide.html.j2`): varia os slides internos
  sem duplicar os templates de gráfico.
- **Layouts do kit sem prefixo `kit:`**: a marca usa o id (`foto-cheia`, `tipografico`, `split`;
  `documento`, `destaque`, `texto`) ou cria um layout com o mesmo id em `brands/<slug>/layouts/`,
  que substitui o do kit.
- **Sem migração do banco**: layout, créditos e candidatas ficam no JSON do post (`_layout`, `_photo`);
  a foto baixada se chama `pexels-<id>.jpg`, e é por esse nome que não se repete.
- **Rodízio**: conta o último post esperando aprovação, aprovado ou publicado (assim dois posts da mesma
  semana não saem com a mesma capa); versões substituídas não contam.
- **Ajuste só no LinkedIn**: pedido de ajuste que fala do LinkedIn e não fala de Instagram, carrossel,
  stories, capa, slide ou legenda refaz só a peça do LinkedIn (sem passar de novo pelo Revisor).
- **Fora desta versão**: ponto focal da foto (`object-position`), crédito do fotógrafo na legenda
  (`credit_in_caption`) e `/layouts` para a empresa trocar layouts pelo Telegram.
