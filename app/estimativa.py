"""Estimativa de tamanho de uma coleta ANTES de enfileirar (e se ela cabe no disco).

- DATASUS: soma dos arquivos na fonte x fator medido (CSV / compactado).
- Demais dados: media das coletas anteriores do mesmo dado x numero de partes.
- Sem base nenhuma: devolve so o numero de partes (tamanho desconhecido), sem inventar."""
import logging

from sqlalchemy import func, select

from app import datasus, guarda_disco, transparencia
from app.models import Documento, DownloadStatus

log = logging.getLogger(__name__)


def _unidades(spec, req) -> list[tuple[dict, str]]:
    from app.tasks import expande_grupos, orgaos_do_recorte

    ini, fim = (req.ano_ini, req.mes_ini), (req.ano_fim, req.mes_fim)
    sel = expande_grupos(spec, [str(o).upper() for o in req.orgaos]) if req.orgaos else None
    unidades: list[tuple[dict, str]] = []
    for recorte in transparencia.build_recortes(spec, ini, fim):
        if spec.granularity == "range":
            unidades.append((recorte, "+".join(sel) if sel else "*"))
            continue
        orgs = sel or [g["sigla"] for g in orgaos_do_recorte(spec, recorte.get("ano", ini[0]), recorte.get("mes") or 0)]
        unidades += [(recorte, o) for o in (orgs or ["*"])]
    return unidades


def _media_historica(s, slug: str):
    """(bytes medios por parte, fracao das partes que traz arquivo) das coletas anteriores, ou None."""
    prefixo = f"transparencia://{slug}/"
    media, n = s.execute(
        select(func.avg(Documento.tamanho_bytes), func.count()).where(
            Documento.url_origem.startswith(prefixo, autoescape=True), Documento.status_download == DownloadStatus.SUCCESS,
            Documento.tamanho_bytes.is_not(None))
    ).one()
    if not n:
        return None
    vazias = s.execute(
        select(func.count()).where(Documento.url_origem.startswith(prefixo, autoescape=True),
                                   Documento.status_download == DownloadStatus.SEM_DADOS)
    ).scalar_one()
    return float(media), n / (n + vazias)


def estimar(s, req) -> dict:
    livre = guarda_disco.livre_bytes()
    base = {"unidades": None, "bytes": None, "base": None, "livre_bytes": livre,
            "pausa_gb": round(guarda_disco.LIMITE_PAUSA / guarda_disco.GB), "cabe": None}
    spec = transparencia.get_spec(req.dataset)
    if spec is None:  # "*" (todos os datasets) e desconhecidos: sem estimativa
        return base
    try:
        unidades = _unidades(spec, req)
    except Exception:
        log.exception("Estimativa: nao consegui contar as partes de %s", req.dataset)
        return base
    base["unidades"] = len(unidades)
    est = None
    try:
        if req.dataset in datasus.FATOR_CSV:
            est = datasus.estimar_bytes(req.dataset, [(r, o) for r, o in unidades if o != "*"])
            base["base"] = "arquivos na fonte"
        else:
            hist = _media_historica(s, req.dataset)
            if hist:
                est = round(hist[0] * len(unidades) * hist[1])
                base["base"] = "média das coletas anteriores"
    except Exception:
        log.exception("Estimativa: falhou para %s", req.dataset)
    if est:
        base["bytes"] = est
        if livre is not None:
            base["cabe"] = (livre - est) >= guarda_disco.LIMITE_PAUSA
    return base
