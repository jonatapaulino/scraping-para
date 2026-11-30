"""Assembleia Legislativa do Estado do Para (ALEPA) — portal da transparencia.

As paginas de alepa.pa.gov.br/Transparencia sao iframes de paineis DevExpress
Dashboard hospedados em alepa.quartertec.com.br. A API do painel e publica (sem
login/cookie) e devolve a grade inteira, todos os anos, numa chamada:
  GET /api/dashboard/data?dashboardId=dashboardNN&itemId=<grade>

SOMENTE leitura (GET de dados). Nunca chamar as rotas de edicao do painel.

Formato da resposta: ItemData.DataStorageDTO tem EncodeMaps (valores distintos
de cada dimensao) e Slices; na fatia com mais chaves, cada linha e
"[i0,i1,...]" (indices nos EncodeMaps, -1 = vazio) -> {pos: valor da medida}.
ViewModel.Columns diz a ordem, o titulo e o DataId de cada coluna.

Faltam: diarias dos servidores (dashboard54, depende de parametro) e receitas
(dashboard51, depende de filtro de ano)."""

import logging
import re
import time
from typing import Iterator, Optional

from app import config, http_client

log = logging.getLogger(__name__)

BASE = config.ALEPA_DASH_BASE
ALEPA_SIGLA = "ALEPA"
_H = {"Accept": "application/json", "Referer": f"{BASE}/Portal/VisualizarDashboard"}

# unidades gestoras que aparecem nas grades (coluna "Cód. UG")
UGS = {
    "010101": ("ALEPA", "Assembleia Legislativa do Estado do Pará"),
    "010102": ("PSSP-ALEPA", "Plano de Seguridade Social dos Parlamentares (ALEPA)"),
    "010103": ("FRTPA", "Fundação Rádio e Televisão da ALEPA (010103)"),
    "060201": ("FRTPA", "Fundação Rádio e Televisão da ALEPA (060201)"),
    "090201": ("FELEPA", "Fundo/Escola do Legislativo (FELEPA)"),
    "840221": ("IGEPPS ALEPA", "IGEPPS — Fundo Financeiro da ALEPA"),
}

# slug -> (dashboardId, itemId da grade)
PAINEIS = {
    "alepa_despesas": ("dashboard55", "gridDashboardItem8"),        # empenhos 2014+
    "alepa_pagamentos": ("dashboard60", "gridDashboardItem1"),      # ordem cronologica
    "alepa_verba_indenizatoria": ("dashboard57", "gridDashboardItem2"),
    "alepa_diarias_deputados": ("dashboard58", "gridDashboardItem2"),
    "alepa_contratos": ("dashboard52", "gridDashboardItem1"),
    "alepa_licitacoes": ("dashboard59", "gridDashboardItem2"),
    "alepa_terceirizados": ("dashboard62", "gridDashboardItem1"),
    "alepa_obras": ("dashboard53", "gridDashboardItem6"),
}

_DATA_ISO = re.compile(r"^(\d{4}-\d{2}-\d{2})T00:00:00(\.0+)?$")


def alepa_orgaos(ano=None, mes=None) -> list[dict]:
    vistos, out = set(), []
    for sigla, nome in UGS.values():
        if sigla not in vistos:
            vistos.add(sigla)
            out.append({"sigla": sigla, "orgao": nome.split(" (0")[0]})
    return out


def _get(client, dash: str, item: str) -> dict:
    ultimo = None
    for tentativa in range(4):
        try:
            r = client.get(f"{BASE}/api/dashboard/data",
                           params={"dashboardId": dash, "itemId": item}, headers=_H)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            ultimo = e
            time.sleep(3 * (tentativa + 1))
    raise ultimo


def _valor(v):
    if isinstance(v, str):
        m = _DATA_ISO.match(v)
        if m:
            return m.group(1)
    return v


def linhas_grade(j: dict) -> Iterator[dict]:
    """Decodifica a resposta de uma grade DevExpress em dicts (titulo -> valor)."""
    st = j["ItemData"]["DataStorageDTO"]
    mapas = st["EncodeMaps"]
    colunas = j["ViewModel"]["Columns"]
    fatias = [s for s in st["Slices"] if s["KeyIds"]]
    if not fatias:
        return
    fatia = max(fatias, key=lambda s: len(s["KeyIds"]))
    chaves, medidas = fatia["KeyIds"], fatia["ValueIds"]
    link = next((c for c in colunas if c.get("UriPattern") and c.get("DataAttributeId")), None)
    for k, v in fatia["Data"].items():
        rec = {}
        for i, idx in enumerate(_indices(k)):
            rec[chaves[i]] = mapas[chaves[i]][idx] if idx >= 0 else None
        for did, pos in medidas.items():
            rec[did] = v.get(str(pos))
        linha = {c["Caption"]: _valor(rec.get(c.get("DataId"))) for c in colunas}
        if link and rec.get(link["DataAttributeId"]) is not None:
            linha["link"] = link["UriPattern"].replace("{0}", str(rec[link["DataAttributeId"]]))
        yield linha


def _indices(chave: str) -> list[int]:
    return [int(x) for x in chave.strip("[]").split(",") if x.strip()]


def _coluna_ug(linha: dict) -> Optional[str]:
    for k in linha:
        if k.replace(".", "").lower().startswith("cód ug") or k.lower().startswith("cod ug"):
            return k
    return None


def _iter(slug: str):
    dash, item = PAINEIS[slug]

    def iter_rows(recorte: dict, siglas: Optional[list]) -> Iterator[dict]:
        quer = {str(s).upper() for s in siglas} if siglas else None
        with http_client.new_client(timeout=300) as c:
            j = _get(c, dash, item)
        n = 0
        for linha in linhas_grade(j):
            col = _coluna_ug(linha)
            sigla = UGS.get(str(linha.get(col)), (ALEPA_SIGLA,))[0] if col else ALEPA_SIGLA
            if quer and sigla.upper() not in quer:
                continue
            n += 1
            yield {"ug_sigla": sigla, **linha}
        log.info("ALEPA %s: %d linhas", slug, n)

    return iter_rows


ITERS = {slug: _iter(slug) for slug in PAINEIS}
