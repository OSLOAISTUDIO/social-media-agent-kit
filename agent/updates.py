"""Aviso de versão nova: compara o VERSION instalado com o do repositório público do kit."""
from __future__ import annotations

import re

import httpx

from .config import PROJECT_DIR

REPO = "OSLOAISTUDIO/social-media-agent-kit"
RAW = f"https://raw.githubusercontent.com/{REPO}/main"
PROMPT_URL = f"https://github.com/{REPO}/blob/main/PROMPT_ATUALIZACAO.md"
_version = PROJECT_DIR / "VERSION"
INSTALLED = _version.read_text().strip() if _version.exists() else "1.0.0"


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", version))


def summary(changelog: str, version: str, limit: int = 1500) -> str:
    """Trecho do CHANGELOG da versão, sem a marcação do Markdown."""
    m = re.search(rf"^## {re.escape(version)}\b[^\n]*\n(.*?)(?=^## |\Z)", changelog, re.M | re.S)
    text = re.sub(r"\*\*|`", "", m.group(1)).strip() if m else ""
    return text if len(text) <= limit else text[:limit].rsplit("\n", 1)[0] + "\n…"


async def newer() -> tuple[str, str] | None:
    """(versão, o que mudou) se há versão mais nova publicada; None se esta é a atual."""
    async with httpx.AsyncClient(timeout=20) as http:
        r = await http.get(f"{RAW}/VERSION")
        r.raise_for_status()
        latest = r.text.strip()
        if _key(latest) <= _key(INSTALLED):
            return None
        log = await http.get(f"{RAW}/CHANGELOG.md")
    return latest, summary(log.text, latest) if log.status_code == 200 else ""
