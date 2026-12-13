"""Zona bruta: o arquivo exatamente como veio da fonte, guardado uma vez e nunca alterado, com um manifesto
(origem, data, tamanho, hash). O tratamento (colunas legiveis etc.) roda a partir dele quantas vezes for preciso,
sem baixar de novo. Piloto: DATASUS."""
import hashlib
import json
from datetime import datetime, timezone

from app import storage

PASTA = "_bruto/datasus"


def _chave(slug: str, uf: str, nome: str) -> str:
    return f"{PASTA}/{slug}/{uf}/{nome}"


def guardar(slug: str, arq: dict, dados: bytes, mdtm: str | None, origem: str) -> None:
    """Grava o arquivo e depois o manifesto (sem manifesto, o arquivo nao conta como guardado)."""
    chave = _chave(slug, arq["uf"], arq["nome"])
    storage.salvar_bytes(dados, chave)
    man = {"slug": slug, "uf": arq["uf"], "ano": arq["ano"], "mes": arq.get("mes"), "nome": arq["nome"],
           "origem": origem, "bytes": len(dados), "sha256": hashlib.sha256(dados).hexdigest(), "mdtm": mdtm,
           "baixado_em": datetime.now(timezone.utc).isoformat()}
    storage.salvar_bytes(json.dumps(man, ensure_ascii=False).encode(), chave + ".json")


def _le_manifesto(caminho) -> dict | None:
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def manifesto(slug: str, uf: str, nome: str) -> dict | None:
    return _le_manifesto(storage.caminho(_chave(slug, uf, nome) + ".json"))


def manifestos(slug: str) -> list[dict]:
    pasta = storage.caminho(f"{PASTA}/{slug}")
    if not pasta.is_dir():
        return []
    return [m for m in (_le_manifesto(p) for p in sorted(pasta.glob("*/*.json"))) if m]


def ler(man: dict) -> bytes:
    """Conteudo bruto, conferido pelo hash do manifesto. ValueError se sumiu ou nao confere."""
    caminho = storage.caminho(_chave(man["slug"], man["uf"], man["nome"]))
    try:
        dados = caminho.read_bytes()
    except OSError as exc:
        raise ValueError(f"arquivo bruto sumiu: {man['nome']}") from exc
    if hashlib.sha256(dados).hexdigest() != man["sha256"]:
        raise ValueError(f"arquivo bruto corrompido: {man['nome']}")
    return dados
