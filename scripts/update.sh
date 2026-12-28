#!/bin/zsh
# Atualiza esta instalação com a versão mais nova do kit (patch do repositório público).
#
# Uso:  ./scripts/update.sh            última versão publicada (branch main do kit)
#       Primeira vez (instalação sem este script), na pasta da instalação:
#       zsh <(curl -fsSL https://raw.githubusercontent.com/OSLOAISTUDIO/social-media-agent-kit/main/scripts/update.sh)
#       ./scripts/update.sh v1.1.0     uma versão específica (tag)
#       ./scripts/update.sh --push     atualiza e já envia ao GitHub da empresa (o Railway faz o deploy)
#
# O que faz: confere que não há alteração pendente, busca o kit, junta a versão nova (git merge, sem
# reescrever o histórico da empresa), instala dependências novas, roda os testes e mostra o que mudou
# e as variáveis novas a cadastrar. O pacote da marca (brands/<slug>/) nunca é tocado pelo kit.
set -e
# Roda na raiz do repositório da instalação (também quando chamado pelo curl, sem arquivo local)
cd "$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
KIT_URL="https://github.com/OSLOAISTUDIO/social-media-agent-kit.git"
VENV="$HOME/.venvs/social-media-agent"
REF="main"; PUSH=0
for a in "$@"; do
  case "$a" in
    --push) PUSH=1 ;;
    *) REF="$a" ;;
  esac
done

[[ -d .git ]] || { echo "Esta pasta não é um repositório git. Veja UPDATE.md (caminho sem git)."; exit 1; }
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  echo "Há alterações não salvas. Faça commit (ou git stash) antes de atualizar."; git status --short; exit 1
fi
git remote get-url kit >/dev/null 2>&1 || git remote add kit "$KIT_URL"
OLD="$(cat VERSION 2>/dev/null || echo 1.0.0)"
echo "Versão atual: $OLD · buscando o kit..."
git fetch -q kit --tags
TARGET="kit/$REF"; git rev-parse -q --verify "refs/tags/$REF" >/dev/null && TARGET="$REF"
NEW="$(git show "$TARGET:VERSION" 2>/dev/null || echo '?')"
if git merge-base --is-ancestor "$TARGET" HEAD; then
  echo "Já está na versão $OLD (nada novo em $REF)."
  (( PUSH )) || exit 0
  # Com --push segue: é o caso de quem resolveu um conflito ou atualizou antes sem enviar
  echo "Conferindo e enviando o que ainda não foi para o GitHub..."
elif echo "Aplicando a versão $NEW..."; ! git merge --no-edit -m "Atualiza o kit para a versão $NEW" "$TARGET"; then
  echo "\nConflito ao juntar a versão nova (arquivos do motor que a empresa também alterou):"
  git diff --name-only --diff-filter=U | sed 's/^/  - /'
  echo "Resolva cada arquivo (mantenha as mudanças do kit e reaplique as suas), depois:"
  echo "  git add <arquivos> && git commit && ./scripts/update.sh --push"
  echo "Para desistir: git merge --abort"
  exit 1
fi

TESTS_OK=1
if [[ -x "$VENV/bin/pip" ]]; then
  echo "Instalando dependências novas..."
  "$VENV/bin/pip" install -q -r requirements.txt
  echo "Rodando os testes..."
  if "$VENV/bin/python" -m tests.test_agents >/dev/null 2>&1; then
    echo "  ✓ testes dos agentes ok"
  else
    TESTS_OK=0; echo "  ✗ testes dos agentes falharam: rode ./run.sh test para ver o detalhe"
  fi
  if "$VENV/bin/python" -m tests.test_layouts >/dev/null 2>&1 && "$VENV/bin/python" -m tests.test_runway >/dev/null 2>&1 \
     && "$VENV/bin/python" -m tests.test_higgsfield >/dev/null 2>&1; then
    echo "  ✓ testes de layouts, fotos, LinkedIn, Runway e Higgsfield ok"
  else
    TESTS_OK=0; echo "  ✗ testes de layouts falharam: rode ./run.sh test para ver o detalhe"
  fi
  if "$VENV/bin/python" -m tests.test_fixes >/dev/null 2>&1; then
    echo "  ✓ testes de publicação e do bot ok"
  else
    TESTS_OK=0; echo "  ✗ testes de publicação e do bot falharam: rode ./run.sh test para ver o detalhe"
  fi
  "$VENV/bin/python" -m tests.test_pipeline >/dev/null 2>&1 && echo "  ✓ teste do pipeline ok" || \
    echo "  ! teste do pipeline falhou (pode ser teste antigo, específico da marca): confira com ./run.sh test"
fi

echo "\n===== O que mudou ($OLD → $NEW) ====="
# todas as versões entre a instalada e a nova
awk -v new="$NEW" -v old="$OLD" '$0 ~ "^## "old {exit} $0 ~ "^## "new {p=1} p' CHANGELOG.md

# Layouts (desde a 1.2): marca que ainda não escolheu os padrões escolhe agora (ou depois, com ./run.sh layouts)
for b in brands/*/brand.toml; do
  slug=${b:h:t}
  [[ "$slug" == _template || "$slug" == exemplo ]] && continue
  grep -q '^\[instagram\]' "$b" && continue
  echo "\nA marca $slug ainda não escolheu os layouts do Instagram e do LinkedIn."
  if [[ -t 0 ]]; then
    read -r "ANS?Escolher agora? [S/n] "
    if [[ "$ANS" != [nN]* ]] && "$VENV/bin/python" -m scripts.setup_layouts "$slug"; then
      git add "$b" && git commit -qm "Layouts padrão da marca $slug" && echo "  ✓ brand.toml atualizado e commitado"
    fi
  else
    echo "  Rode: ./run.sh layouts $slug"
  fi
done
if (( PUSH && ! TESTS_OK )); then
  echo "\nNão enviei ao GitHub porque os testes falharam. Corrija e rode: git push origin HEAD"
  exit 1
elif (( PUSH )); then
  if ! git push origin HEAD; then
    echo "\nO GitHub recusou o envio. Se a mensagem acima fala em 'workflow', libere e tente de novo:"
    echo "  gh auth refresh -h github.com -s workflow && ./scripts/update.sh --push"
    echo "  (se você usa token pessoal, em GH_TOKEN por exemplo, marque nele a permissão 'workflow')"
    exit 1
  fi
  echo "\nEnviado ao GitHub da empresa: o Railway começa o deploy (se estiver conectado ao repositório)."
else
  echo "\nPróximo passo: git push origin HEAD  (ou railway up --detach, se o Railway não estiver ligado ao GitHub)"
fi
