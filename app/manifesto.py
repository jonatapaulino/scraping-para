"""Manifesto de cada fonte de coleta (AGENTS.md, secao 4): de onde veio, como, quando e o que veio.

E montado na hora, a partir do que o banco ja registra: nao muda nada nos coletores nem grava arquivo."""

from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select

from app import tasks
from app.models import Documento, DownloadStatus, ScrapingJob, Secretaria

_SEGREDO = ("token", "key", "chave", "senha", "password", "secret", "auth")
_PARAMETROS = ("modo", "caminho", "max_paginas", "pagina_inicial", "passo", "renderizar", "incluir_geometria", "corpo")


def _sem_segredo(url: str) -> str:
    """Endereco sem usuario/senha e com o valor de parametros sigilosos escondido."""
    p = urlsplit(url)
    host = p.netloc.rsplit("@", 1)[-1]
    consulta = parse_qsl(p.query, keep_blank_values=True)
    if any(any(s in k.lower() for s in _SEGREDO) for k, _ in consulta):
        p = p._replace(query=urlencode([(k, "***" if any(s in k.lower() for s in _SEGREDO) else v)
                                        for k, v in consulta], safe="*{}"))
    return urlunsplit(p._replace(netloc=host))


def _modo(sec: Secretaria, cfg: dict) -> str:
    """Um dos modos previstos no contrato: api, microdado, ftp_dbc, arquivo_local ou scraper."""
    if sec.tipo == "envio":
        return "arquivo_local"
    url = cfg.get("url", "").lower()
    if cfg.get("modo") == "pasta":
        return "ftp_dbc" if url.startswith("ftp://") and "datasus" in url else "microdado"
    return "scraper" if cfg.get("modo") == "tabela_html" else "api"


def _iso(momento):
    return momento.astimezone(timezone.utc).isoformat() if momento else None


def da_fonte(s, sec: Secretaria) -> dict:
    cfg = sec.coleta or {}
    docs = s.execute(
        select(Documento)
        .where(Documento.secretaria_id == sec.id, Documento.status_download == DownloadStatus.SUCCESS)
        .order_by(Documento.url_origem)
    ).scalars().all()
    execucao = s.execute(
        select(ScrapingJob).where(ScrapingJob.secretaria_id == sec.id).order_by(ScrapingJob.started_at.desc()).limit(1)
    ).scalar_one_or_none()
    arquivos, anos = [], set()
    for d in docs:
        nome = (d.minio_path or "").rsplit("/", 1)[-1]
        ano = tasks._ano_do_documento(d.url_origem, nome) if not d.url_origem.startswith("coleta://") else "unknown"
        if ano != "unknown":
            anos.add(int(ano))
        arquivos.append({
            "nome": nome, "caminho": d.minio_path, "url_origem": _sem_segredo(d.url_origem),
            "tamanho_bytes": d.tamanho_bytes, "sha256": d.hash_sha256,
            "baixado_em": _iso(d.downloaded_at), "conteudo_mudou_em": _iso(d.alterado_em),
        })
    return {
        "fonte": sec.sigla,
        "modo_coleta": _modo(sec, cfg),
        "url_origem": _sem_segredo(cfg.get("url") or sec.url_base),
        # os cabecalhos ficam de fora de proposito: podem ter token de acesso
        "parametros": {k: cfg[k] for k in _PARAMETROS if cfg.get(k) not in (None, "")},
        # anos que aparecem no endereco ou no nome dos arquivos; o periodo dos DADOS so se sabe lendo-os
        "anos_nos_nomes": sorted(anos),
        "unidade_de_medida": None,  # preenchida na camada silver, por coluna
        "ultima_execucao": None if execucao is None else {
            "inicio": _iso(execucao.started_at), "fim": _iso(execucao.completed_at),
            "situacao": execucao.status.value,
        },
        "arquivos": arquivos,
    }


def montar(s, sigla: str = "") -> dict:
    consulta = select(Secretaria).where(Secretaria.tipo.in_(("coleta", "envio"))).order_by(Secretaria.sigla)
    if sigla:
        consulta = consulta.where(Secretaria.sigla == sigla.strip().upper())
    return {
        "gerado_em": datetime.now(timezone.utc).isoformat(),
        "fontes": [da_fonte(s, sec) for sec in s.execute(consulta).scalars().all()],
    }
