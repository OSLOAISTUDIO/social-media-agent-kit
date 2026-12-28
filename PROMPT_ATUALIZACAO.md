# Prompt de atualização

Cole o texto abaixo numa sessão do Claude Code aberta **na pasta da instalação da empresa** (onde
ficam `agent/`, `brands/` e `VERSION`). Funciona a partir de qualquer versão.

---

Atualize o Social Media Agent desta pasta para a última versão do kit público
https://github.com/OSLOAISTUDIO/social-media-agent-kit e me explique em português simples o que mudou.

1. Confira onde estamos: `cat VERSION`, `git status`, `git remote -v`, e qual marca está em `brands/` (fora
   `_template` e `exemplo`). Se houver alteração não salva, me mostre e pergunte antes de seguir. Se o remoto `kit`
   existir e apontar para outro endereço, troque para `https://github.com/OSLOAISTUDIO/social-media-agent-kit.git`.
2. Leia no CHANGELOG do kit as versões entre a instalada e a nova. Antes de enviar, me avise do que apaga ou muda
   algo sozinho. Na 1.5: peças de posts encerrados há mais de 90 dias saem do volume e do Supabase. Se eu quiser
   guardar tudo, defina `RETENTION_DAYS=0` na plataforma de deploy antes do passo 6. Na 1.6: os microlabels (contador,
   rótulo acima do título, etiqueta, rodapé pequeno) somem de todas as peças, inclusive nos layouts próprios da marca.
3. Atualize sem enviar:
   `zsh <(curl -fsSL https://raw.githubusercontent.com/OSLOAISTUDIO/social-media-agent-kit/main/scripts/update.sh)`
   Se der conflito, mantenha a versão nova do kit, reaplique por cima só o que esta instalação tem de próprio e me
   mostre o que você manteve. Sem git (pasta baixada como ZIP): siga "Sem git" no UPDATE.md.
4. Se a marca ainda não escolheu os layouts (sem `[instagram]` no `brand.toml`), rode `./run.sh layouts` comigo.
   Se ela tem layouts próprios em `brands/<slug>/layouts`, gere as amostras e me mostre como ficaram.
5. Rode `./run.sh test`. Se algo falhar, pare e me mostre; não envie.
6. Me peça o ok e então envie: `git push origin HEAD`. Se o GitHub recusar por causa de `workflow`, rode
   `gh auth refresh -h github.com -s workflow` e repita (se a conta usa token pessoal, me peça para marcar nele a
   permissão `workflow`). O deploy sai pela plataforma da empresa; no Railway sem
   GitHub conectado, confira a conta com `railway whoami` e rode `railway up --detach`.
7. Confirme nos logs a linha "Agent de social media no ar" e me peça para mandar `/status` no Telegram: a primeira
   linha mostra a versão nova.
8. Me pergunte se quero ligar o Higgsfield (opcional, pago). Se sim, me passe o comando para eu rodar e digitar a chave:
   `./scripts/set_secrets.sh agent HIGGSFIELD_API_KEY`. Depois, aprovar um tema mostra o botão [Gerar com Higgsfield].

Regras: não mude nada fora desta pasta nem o conteúdo de `brands/`; nunca peça chaves no chat (chave nova é com
`./scripts/set_secrets.sh agent NOME_DA_CHAVE`, digitação oculta).
