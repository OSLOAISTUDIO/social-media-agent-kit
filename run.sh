#!/bin/zsh
# Sobe o agente. Primeira vez: ./run.sh setup
set -e
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
VENV="$HOME/.venvs/social-media-agent"
if [[ "$1" == "setup" ]]; then
  # O python3 que vem no macOS é antigo: procura um 3.11 ou mais novo
  PY=""
  for p in python3.13 python3.12 python3.11 python3; do
    command -v $p >/dev/null && $p -c 'import sys; sys.exit(sys.version_info < (3, 11))' && { PY=$p; break; }
  done
  [[ -n "$PY" ]] || { echo "Precisa do Python 3.11 ou mais novo (ex.: brew install python@3.12)."; exit 1; }
  "$PY" -m venv "$VENV"
  "$VENV/bin/pip" install -q -r requirements.txt
  "$VENV/bin/python" -m playwright install chromium
  [[ -f .env ]] || cp .env.example .env
  echo "Pronto. Preencha o .env e rode ./run.sh"
  exit 0
fi
if [[ "$1" == "layouts" ]]; then  # escolher os layouts padrão da marca: ./run.sh layouts [<slug>]
  exec "$VENV/bin/python" -m scripts.setup_layouts "${2:-$(grep -E '^BRAND=' .env 2>/dev/null | cut -d= -f2)}"
fi
if [[ "$1" == "test" ]]; then
  "$VENV/bin/python" -m tests.test_pipeline
  "$VENV/bin/python" -m tests.test_layouts
  "$VENV/bin/python" -m tests.test_runway
  "$VENV/bin/python" -m tests.test_higgsfield
  "$VENV/bin/python" -m tests.test_fixes
  exec "$VENV/bin/python" -m tests.test_agents
fi
exec "$VENV/bin/python" -m agent.main
