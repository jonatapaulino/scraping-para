"""Espelho de pastas publicas (listagem HTML estilo Apache): baixa os arquivos COMO ESTAO.

Serve para fontes que publicam .zip/.csv/.xls/.pdf em pastas, como o FTP do IBGE
(ftp.ibge.gov.br). Cada fonte e uma tabela de regras: para cada "orgao" (sigla), quais
pastas olhar, se desce nas subpastas e que nomes de arquivo aceitar.

O "orgao" aqui e o recorte da coleta (PA = so o Para, BR = Brasil inteiro, DOC =
documentacao). "Todos os orgaos" no painel pega so os marcados como padrao (Para e
documentacao): o Brasil inteiro e pesado e so entra se for escolhido.

SOMENTE leitura do site publico."""

import html
import logging
import re
import unicodedata
from typing import Callable, Iterator, Optional
from urllib.parse import quote, unquote

from app import http_client

log = logging.getLogger(__name__)

IBGE = "https://ftp.ibge.gov.br/"
MAX_PROFUNDIDADE = 8

_LINHA = re.compile(
    r'<a href="([^"?/][^"]*)">[^<]*</a>\s*</td><td align="right">[^<]*</td><td align="right">([^<]*)</td>'
)


def regra(dir_: str, rec: bool = False, rx: Optional[str] = None, sub: str = "") -> dict:
    """dir_: pasta (relativa a base) · rec: desce nas subpastas · rx: nome do arquivo
    (so casa os que combinam) · sub: pasta de destino dentro do orgao."""
    return {"dir": dir_, "rec": rec, "rx": re.compile(rx, re.IGNORECASE) if rx else None, "sub": sub}


def _tamanho(txt: str) -> Optional[int]:
    txt = txt.strip()
    m = re.match(r"([\d.]+)\s*([KMG]?)", txt)
    if not m:
        return None
    return int(float(m.group(1)) * {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}[m.group(2)])


def _href(raw: str) -> str:
    """href como veio (latin-1 do decode) -> percent-encoded em UTF-8 puro."""
    return quote(raw.encode("latin-1", "ignore"), safe="/%")


def _nome_seguro(txt: str) -> str:
    """Nome de arquivo/pasta sem acento e sem caracteres problematicos."""
    s = unicodedata.normalize("NFKD", txt)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_") or "arquivo"


def listar(url: str) -> list[tuple[str, bool, Optional[int]]]:
    """[(href percent-encoded, e_pasta, tamanho)] de uma pasta do servidor."""
    with http_client.new_client() as c:
        resp = c.get(url)
        resp.raise_for_status()
        pagina = resp.content.decode("latin-1")
    out = []
    for h, tam in _LINHA.findall(pagina):
        h = html.unescape(h)
        if h.startswith(("http:", "https:", "/")):
            continue
        out.append((_href(h), h.endswith("/"), _tamanho(tam)))
    return out


def varrer(base: str, r: dict, _dir: Optional[str] = None, _sub: Optional[str] = None,
           _nivel: int = 0) -> Iterator[dict]:
    """Arquivos de uma regra: {'url','sub','nome'} (nome e sub ja sem acento)."""
    atual = _dir if _dir is not None else r["dir"]
    sub = _sub if _sub is not None else r["sub"]
    for href, eh_pasta, _tam in listar(base + atual):
        nome = _nome_seguro(unquote(href).rstrip("/"))
        if eh_pasta:
            if r["rec"] and _nivel < MAX_PROFUNDIDADE:
                yield from varrer(base, r, atual + href, f"{sub}/{nome}".strip("/"), _nivel + 1)
            continue
        if r["rx"] and not r["rx"].search(unquote(href)):
            continue
        yield {"url": base + atual + href, "sub": sub, "nome": nome}


# ---------------------------------------------------------------- fontes
CENSO22 = "Censos/Censo_Demografico_2022/Microdados_e_Areas_de_Ponderacao/"
CENSO22_MICRO = CENSO22 + "Microdados_de_acesso_Publico/"
CENSO10_AMOSTRA = "Censos/Censo_Demografico_2010/Resultados_Gerais_da_Amostra/Microdados/"
PNADC = "Trabalho_e_Rendimento/Pesquisa_Nacional_por_Amostra_de_Domicilios_continua/Trimestral/Microdados/"

# slug -> {base, granularidade, orgaos: {sigla: (nome, padrao, regras(recorte))}}
FONTES: dict[str, dict] = {
    "ibge_censo2022": {
        "base": IBGE, "gran": "snapshot",
        "orgaos": {
            "PA": ("Pará — microdados do Censo 2022 (CSV e TXT)", True, lambda r: [
                regra(CENSO22_MICRO + "csv/", rx=r"^15_PA\.zip$", sub="csv"),
                regra(CENSO22_MICRO + "txt/", rx=r"^15_PA\.zip$", sub="txt")]),
            "DOC": ("Documentação, dicionários e áreas de ponderação", True, lambda r: [
                regra(CENSO22 + "Documentacao/", rec=True, sub="Documentacao"),
                regra(CENSO22 + "Areas_de_Ponderacao/", sub="Areas_de_Ponderacao"),
                regra(CENSO22, rx=r"\.(pdf|txt)$")]),
            "BR": ("Brasil — todas as UFs (grande)", False, lambda r: [
                regra(CENSO22_MICRO + "csv/", rx=r"\.zip$", sub="csv"),
                regra(CENSO22_MICRO + "txt/", rx=r"\.zip$", sub="txt")]),
        },
    },
    "ibge_censo2010": {
        "base": IBGE, "gran": "snapshot",
        "orgaos": {
            "PA": ("Pará — microdados da amostra do Censo 2010", True, lambda r: [
                regra(CENSO10_AMOSTRA, rx=r"^PA\.zip$")]),
            "PA_CNEFE": ("Pará — cadastro de endereços (CNEFE) do Censo 2010", True, lambda r: [
                regra("Censos/Censo_Demografico_2010/Cadastro_Nacional_de_Enderecos_Fins_Estatisticos/PA/", rec=True)]),
            "DOC": ("Documentação dos microdados do Censo 2010", True, lambda r: [
                regra(CENSO10_AMOSTRA, rx=r"^(Documentacao\.zip|.*\.txt)$")]),
            "BR": ("Brasil — todas as UFs (grande)", False, lambda r: [
                regra(CENSO10_AMOSTRA, rx=r"^[A-Z]{2}\.zip$")]),
        },
    },
    "ibge_pnadc": {
        "base": IBGE, "gran": "ano",
        "orgaos": {
            "BR": ("Brasil — PNAD Contínua trimestral (o estado é uma coluna do arquivo)", True,
                   lambda r: [regra(PNADC + f"{r['ano']}/", sub=str(r["ano"]))]),
        },
    },
    "ibge_pnadc_doc": {
        "base": IBGE, "gran": "snapshot",
        "orgaos": {
            "DOC": ("Documentação, dicionários e notas da PNAD Contínua", True, lambda r: [
                regra(PNADC + "Documentacao/", rec=True, sub="Documentacao"),
                regra(PNADC, rx=r"\.(pdf|txt)$")]),
        },
    },
}


def periodos(slug: str) -> list[dict]:
    fonte = FONTES[slug]
    if fonte["gran"] == "snapshot":
        return []
    anos = sorted(int(unquote(h).rstrip("/")) for h, pasta, _ in listar(fonte["base"] + PNADC)
                  if pasta and re.fullmatch(r"\d{4}/?", unquote(h)))
    return [{"ano": a, "mes": None} for a in anos]


def orgaos(slug: str) -> list[dict]:
    return [{"sigla": s, "orgao": nome} for s, (nome, _pad, _f) in FONTES[slug]["orgaos"].items()]


def orgaos_padrao(slug: str) -> tuple:
    return tuple(s for s, (_n, pad, _f) in FONTES[slug]["orgaos"].items() if pad)


def arquivos(slug: str, recorte: dict, siglas: Optional[list]) -> Iterator[dict]:
    """{'url','orgao','sub','nome'} dos arquivos do recorte. Sem siglas: so os orgaos padrao."""
    fonte = FONTES[slug]
    todos = fonte["orgaos"]
    escolhidos = [str(s).upper() for s in siglas] if siglas else [s for s, (_n, pad, _f) in todos.items() if pad]
    for sigla in escolhidos:
        if sigla not in todos:
            continue
        for r in todos[sigla][2](recorte):
            for a in varrer(fonte["base"], r):
                yield {**a, "orgao": sigla}


def fabrica(slug: str) -> tuple[Callable, Callable, Callable]:
    """(list_periods, list_orgaos, iter_docs) no formato do DatasetSpec."""
    return (lambda: periodos(slug), lambda ano=None, mes=None: orgaos(slug),
            lambda recorte, siglas: arquivos(slug, recorte, siglas))
