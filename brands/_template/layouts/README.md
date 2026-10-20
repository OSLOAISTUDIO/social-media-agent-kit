# Layouts da marca

Aqui ficam os layouts **da empresa**, feitos uma vez no setup a partir das referências que ela envia.
O agente não interpreta as referências a cada post: elas viram templates aqui.

```
layouts/
  instagram/<id>/
    cover.html.j2     capa (obrigatório)
    style.css         opcional: varia também os slides internos (ex.: fundo invertido)
    ref/              as referências que a empresa enviou (png, jpg, pdf), só para documentação
  linkedin/<id>/
    piece.html.j2     a peça inteira (documento: várias seções .art; destaque: uma)
    ref/
```

Um layout com o mesmo id de um pronto do kit (`agent/render/layouts/`) substitui o do kit.
Depois de criar, declare no `brand.toml` (`[instagram] rotation` e `[[instagram.layouts]]`).

## Como converter uma referência em template

1. Peça 3 referências de capa do Instagram e 1 a 3 do LinkedIn, com uma frase sobre cada uma.
2. Copie um template pronto do kit como ponto de partida (`agent/render/layouts/instagram/split/cover.html.j2`,
   `agent/render/layouts/linkedin/documento/piece.html.j2`) e ajuste até ficar como a referência.
3. Use só os tokens da marca, nunca cores fixas: `var(--ink)`, `var(--serene)` (fundo), `var(--azure)`
   (acento), `var(--surface)`; no LinkedIn `var(--paper)`, `var(--ink)`, `var(--accent)`, `var(--surface)`.
4. Funcione em 4:5 e 9:16: `story` é verdadeiro nos stories (área segura: 250px no topo, 320px na base).
5. Confira lado a lado com a referência:
   `BRAND=<slug> python -m tests.render_sample --all-layouts --photo <uma-foto.jpg>`
   e depois `python -m scripts.check_brand <slug>`.

## Variáveis disponíveis

Capa do Instagram (dentro do loop de slides): `s` (o slide: `title`, `lead`, `eyebrow`, `tag`), `i`,
`story`, `photo_cover` (vazio quando não há foto), `kicker`, `site_url`, `brand_name`, `assets`,
`v` (cores, fontes e logos do `[visual]`), `paper_rgb`, `ink_rgb`. Classes prontas: `.art`, `.pad`,
`.dark`, `.photo`, `.top`, `.logo`, `.micro`, `.stage`, `.foot`, `.eyebrow`, `.tag`, `.lead`, `.grid`.
O `id` da `<section class="art">` precisa ser `slide-{{ '%02d' % (i + 1) }}`.

LinkedIn (`{% extends "linkedin/base.html.j2" %}` e o bloco `pieces`): `piece` (`kicker`, `headline`,
`subhead`, `chart` ou nulo, `pages[]` com `title`, `text`, `big`, `source`, e `closing`), `photo`, `W`,
`H`, `kicker`, `site_url`, `brand_name`, `assets`, `v`, `colors` (cores das séries). `chart` tem
`axis_min_label`, `axis_max_label`, `max_value`, `items[]` (`label`, `value`, `display`, `note`) e
`source`; ele só vem preenchido em layout com `chart = true` no `[[linkedin.layouts]]`. Para um layout
com capa própria e as páginas de detalhe do kit, inclua `{% include "linkedin/_pages.html.j2" %}`.
