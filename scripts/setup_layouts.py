"""Escolhe os layouts padrão da marca (Instagram e LinkedIn) e a fonte das fotos, e grava no brand.toml.

Uso interativo:  ./run.sh layouts [<slug>]        (ou python -m scripts.setup_layouts <slug>)
Sem perguntas:   python -m scripts.setup_layouts <slug> --instagram foto-cheia,tipografico,split \\
                     --linkedin infografico-doc,infografico --photos search_then_library

Só troca as linhas rotation/source do brand.toml (os [[instagram.layouts]] da marca ficam como estão).
Layouts próprios da empresa (feitos a partir das referências dela) aparecem na lista junto com os do kit.
Depois, confira as peças: BRAND=<slug> python -m tests.render_sample --all-layouts
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PHOTOS = {"search_then_library": "busca grátis no Pexels e, sem foto boa, as fotos da marca (assets/photos)",
          "search": "só a busca no Pexels", "library": "só as fotos da marca (assets/photos)"}


def arg(name: str) -> str | None:
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else None


def set_key(text: str, section: str, key: str, value: str) -> str:
    """Troca (ou cria) `key = value` dentro de [section]; cria a seção no fim se ela não existir."""
    head = re.search(rf"^\[{re.escape(section)}\]\s*$", text, re.M)
    line = f"{key} = {value}"
    if not head:
        return text.rstrip() + f"\n\n[{section}]\n{line}\n"
    nxt = re.search(r"^\[", text[head.end():], re.M)
    end = head.end() + (nxt.start() if nxt else len(text) - head.end())
    body = text[head.end():end]
    if re.search(rf"^{key}\s*=", body, re.M):
        body = re.sub(rf"^{key}\s*=.*$", line, body, count=1, flags=re.M)
    else:
        body = f"\n{line}" + body
    return text[:head.end()] + body + text[end:]


def choose(network: str, cat: dict, current: list[str], default: list[str], fixed: str | None) -> list[str]:
    if fixed is not None:
        ids = [x.strip() for x in fixed.split(",") if x.strip()]
    else:
        print(f"\n== {network.capitalize()}: layouts disponíveis")
        keys = list(cat)
        for i, k in enumerate(keys, 1):
            lay = cat[k]
            own = " (da marca)" if lay.get("_own") else ""
            print(f"  {i}. {k}{own}: {lay.get('desc') or lay['name']}")
        print(f"  atual: {', '.join(current) or 'nenhum'}")
        ans = input(f"Ordem do rodízio (números ou ids separados por vírgula; Enter = {', '.join(default)}): ").strip()
        if not ans:
            return default
        ids = [keys[int(x) - 1] if x.strip().isdigit() and 0 < int(x) <= len(keys) else x.strip()
               for x in ans.split(",") if x.strip()]
    bad = [x for x in ids if x not in cat]
    if bad:
        raise SystemExit(f"{network}: layout desconhecido: {', '.join(bad)} (opções: {', '.join(cat)})")
    return ids


def main():
    slug = next((a for a in sys.argv[1:] if not a.startswith("--") and sys.argv[sys.argv.index(a) - 1]
                 not in ("--instagram", "--linkedin", "--photos")), None) or os.getenv("BRAND")
    if not slug or not (ROOT / "brands" / slug / "brand.toml").exists():
        raise SystemExit("Uso: python -m scripts.setup_layouts <slug>  (a marca precisa existir em brands/<slug>)")
    os.environ["BRAND"] = slug
    os.environ.setdefault("DATA_DIR", f"/tmp/social-media-agent-setup-{slug}")
    from agent import layouts  # noqa: E402  (lê o brand.toml da marca escolhida)

    f = ROOT / "brands" / slug / "brand.toml"
    text = f.read_text(encoding="utf-8")
    noask = "--instagram" in sys.argv or "--linkedin" in sys.argv or "--photos" in sys.argv
    picks = {}
    for net, default in (("instagram", ["foto-cheia", "tipografico", "split"]),
                         ("linkedin", ["infografico-doc", "infografico"])):
        cat = layouts.catalog(net)
        for lid in cat:  # layouts com template próprio em brands/<slug>/layouts/
            cat[lid]["_own"] = (ROOT / "brands" / slug / "layouts" / net / lid).exists()
        fixed = arg(f"--{net}") if noask else None
        if noask and fixed is None:
            continue
        picks[net] = choose(net, cat, layouts.rotation(net), default, fixed)
    src = arg("--photos")
    if not noask:
        print("\n== Fotos dos layouts com foto")
        for i, (k, d) in enumerate(PHOTOS.items(), 1):
            print(f"  {i}. {k}: {d}")
        ans = input("Fonte (Enter = search_then_library): ").strip()
        src = list(PHOTOS)[int(ans) - 1] if ans.isdigit() and 0 < int(ans) <= len(PHOTOS) else (ans or "search_then_library")
    if src and src not in PHOTOS:
        raise SystemExit(f"photos: fonte desconhecida '{src}' (opções: {', '.join(PHOTOS)})")

    for net, ids in picks.items():
        text = set_key(text, net, "rotation", "[" + ", ".join(f'"{x}"' for x in ids) + "]")
    if src:
        text = set_key(text, "photos", "source", f'"{src}"')
    import tomllib
    tomllib.loads(text)  # nunca grava um brand.toml quebrado
    f.write_text(text, encoding="utf-8")
    for net, ids in picks.items():
        print(f"✓ {net}: {' → '.join(ids)}")
    if src:
        print(f"✓ fotos: {src}")
    print(f"\nConfira as peças: BRAND={slug} python -m tests.render_sample --all-layouts --linkedin\n"
          "Depois: commit e deploy (./scripts/update.sh --push já faz o push se a versão for nova; senão, git push).")


if __name__ == "__main__":
    main()
