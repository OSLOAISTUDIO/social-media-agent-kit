# Prompt de atualização

Cole o texto abaixo numa sessão do Claude Code aberta **na pasta da instalação da empresa** (onde
ficam `agent/`, `brands/` e `VERSION`). Troque o que está entre colchetes.

---

Quero atualizar o Social Media Agent desta pasta para a última versão do kit público
https://github.com/OSLOAISTUDIO/social-media-agent-kit (veja VERSION e CHANGELOG.md) e configurar
as novidades para a marca [slug da marca].

1. Confira onde estamos: `cat VERSION`, `git status`, `git remote -v`. Se o remoto `kit` ainda
   apontar para OSLOTEAM, troque para `https://github.com/OSLOAISTUDIO/social-media-agent-kit.git`.
2. Rode `./scripts/update.sh` (sem `--push`). Se der conflito, resolva mantendo a versão nova do kit
   e reaplicando por cima o que esta instalação tem de próprio (personalizações de motor da marca),
   e me mostre o que você manteve.
3. Layouts: rode `./run.sh layouts [slug]` comigo. Padrões que eu quero:
   - Instagram, rodízio: [ex.: foto-cheia, tipografico, split | "os da marca"]
   - LinkedIn: [ex.: infografico-doc, infografico]
   - Fotos: [search_then_library | library | search]
   Se eu tiver referências de layout da empresa em [pasta], converta em templates seguindo
   `brands/[slug]/layouts/README.md` (ou `brands/_template/layouts/README.md`) antes de escolher.
4. Gere as amostras com `BRAND=[slug] ~/.venvs/social-media-agent/bin/python -m tests.render_sample --all-layouts --linkedin`
   e me mostre a capa de cada layout para eu aprovar.
5. Chaves novas opcionais (eu cadastro, digitação oculta; nunca peça no chat):
   `./scripts/set_secrets.sh agent PEXELS_API_KEY RUNWAY_API_KEY`.
6. Rode `./run.sh test`; com tudo ok, `git push origin HEAD` (o deploy sai pela plataforma da empresa;
   no Railway sem GitHub conectado, `railway up --detach`, conferindo antes `railway whoami`).
7. Confira no Telegram: `/status` mostra o rodízio de layouts, as fotos e (com a chave) o Runway.

Regras: não mude nada fora desta pasta; personalização da marca fica em `brands/[slug]/`.
