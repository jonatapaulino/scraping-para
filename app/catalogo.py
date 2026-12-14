"""Catalogo dos dados coletados e exportacao incremental ("o que mudou desde..."), para quem consome os arquivos
(RAG, indicadores). Le o que ja esta no banco; as colunas vem do cabecalho de cada CSV."""
import csv
import mimetypes
import re
import uuid
from datetime import datetime, timezone
from functools import lru_cache

from sqlalchemy import case, func, select, tuple_
from sqlalchemy.orm import Session

from app import storage, tasks
from app.models import Documento, DownloadStatus, Secretaria

LIMITE_MAX = 1000
# Heuristica pelo NOME da coluna: aponta onde PODE haver dado pessoal (quem consome decide). Nomes de municipio,
# orgao etc. nao entram.
_PESSOAL = re.compile(
    r"(cpf|matr[ií]cula|e-?mail|telefone|servidor|credor|favorecido|benefici[aá]rio|nomeprof|cns_prof|"
    r"^nome$|^nome[_ ]?(completo|pessoa|servidor|credor|favorecido|benefici|m[aã]e|pai))", re.I)

# quando o conteudo mudou (registros antigos nao tem alterado_em)
_ALTERADO = func.coalesce(Documento.alterado_em, Documento.downloaded_at, Documento.created_at)
# chave da fonte: o dataset (dados abertos) ou a sigla do portal/coleta
_FONTE = case((Documento.url_origem.startswith("transparencia://"), func.split_part(Documento.url_origem, "/", 3)),
              else_=Secretaria.sigla)


def possiveis_pessoais(colunas: list[str]) -> list[str]:
    return [c for c in colunas if _PESSOAL.search(c.strip())]


@lru_cache(maxsize=4096)
def _cabecalho(caminho: str, _versao: float) -> tuple:
    with open(caminho, encoding="utf-8-sig", errors="replace", newline="") as f:
        linha = f.readline(64 * 1024)
    sep = ";" if linha.count(";") > linha.count(",") else ","
    return tuple(next(csv.reader([linha], delimiter=sep), []))


def colunas_de(minio_path: str | None) -> list[str]:
    """Colunas de um CSV guardado ([] se nao e CSV ou o arquivo sumiu)."""
    if not minio_path or not minio_path.lower().endswith(".csv"):
        return []
    try:
        caminho = storage.caminho(storage.chave(minio_path))
        return list(_cabecalho(str(caminho), caminho.stat().st_mtime))
    except (OSError, ValueError, csv.Error):
        return []


def _periodo_orgao(url: str, sigla: str) -> tuple[str | None, str | None]:
    alvo = tasks.recorte_de_url(url)
    if alvo:
        _ds, r, orgao = alvo
        if "ano_ini" in r:
            periodo = f"{r['ano_ini']}-{r['mes_ini']:02d} a {r['ano_fim']}-{r['mes_fim']:02d}"
        elif r.get("mes"):
            periodo = f"{r['ano']}-{r['mes']:02d}"
        else:
            periodo = str(r["ano"]) if r.get("ano") else None
        return periodo, orgao
    ano = re.search(r"(?<!\d)(19|20)\d{2}(?!\d)", url.split("://", 1)[-1]) if url.startswith("http") else None
    return (ano.group(0) if ano else None), sigla


def _iso(d: datetime | None) -> str | None:
    return d.astimezone(timezone.utc).isoformat() if d else None


def resumo(s: Session, nomes: dict) -> list[dict]:
    """Uma linha por fonte: quantos arquivos, tamanho, ultima mudanca e colunas do arquivo mais recente."""
    ok = (Documento.status_download == DownloadStatus.SUCCESS)
    linhas = s.execute(
        select(_FONTE.label("fonte"), func.count(), func.coalesce(func.sum(Documento.tamanho_bytes), 0),
               func.max(_ALTERADO))
        .join(Secretaria, Secretaria.id == Documento.secretaria_id).where(ok)
        .group_by("fonte").order_by("fonte")
    ).all()
    # o CSV mais recente de CADA fonte numa consulta so (uma por fonte levava dezenas de segundos)
    fontes = (select(_FONTE.label("fonte"), Documento.minio_path.label("caminho"), _ALTERADO.label("quando"))
              .join(Secretaria, Secretaria.id == Documento.secretaria_id)
              .where(ok, Documento.minio_path.ilike("%.csv")).subquery())
    recentes = dict(s.execute(
        select(fontes.c.fonte, fontes.c.caminho).distinct(fontes.c.fonte)
        .order_by(fontes.c.fonte, fontes.c.quando.desc())
    ).all())
    saida = []
    for fonte, n, tam, mudou in linhas:
        colunas = colunas_de(recentes.get(fonte))
        saida.append({"fonte": fonte, "nome": nomes.get(fonte, fonte), "arquivos": n, "bytes": int(tam),
                      "alterado_em": _iso(mudou), "colunas": colunas,
                      "colunas_pessoais": possiveis_pessoais(colunas)})
    return saida


def arquivos(s: Session, fonte: str | None = None, desde: str | None = None, apos: str | None = None,
             limite: int = 200) -> dict:
    """Arquivos prontos, do mais antigo para o mais novo pela data da ultima mudanca. `desde` = so o que mudou
    depois dessa data (ISO); `apos` = cursor devolvido em `proximo`. ValueError em parametro invalido."""
    limite = max(1, min(int(limite), LIMITE_MAX))
    q = (select(Documento, Secretaria.sigla, _ALTERADO.label("alterado"))
         .join(Secretaria, Secretaria.id == Documento.secretaria_id)
         .where(Documento.status_download == DownloadStatus.SUCCESS, Documento.minio_path.is_not(None)))
    if fonte:
        q = q.where(_FONTE == fonte)
    if desde:
        q = q.where(_ALTERADO > _data(desde))
    if apos:
        quando, sep, ident = apos.partition("|")
        if not sep:
            raise ValueError("Cursor inválido")
        q = q.where(tuple_(_ALTERADO, Documento.id) > tuple_(_data(quando), uuid.UUID(ident)))
    linhas = s.execute(q.order_by(_ALTERADO, Documento.id).limit(limite + 1)).all()
    itens = []
    for doc, sigla, alterado in linhas[:limite]:
        periodo, orgao = _periodo_orgao(doc.url_origem, sigla)
        colunas = colunas_de(doc.minio_path)
        nome = doc.minio_path.rsplit("/", 1)[-1]
        itens.append({
            "id": str(doc.id), "fonte": tasks.fonte_do_documento(doc.url_origem, sigla), "orgao": orgao,
            "periodo": periodo, "arquivo": nome, "tipo": mimetypes.guess_type(nome)[0] or "application/octet-stream",
            "bytes": doc.tamanho_bytes, "sha256": doc.hash_sha256, "alterado_em": _iso(alterado),
            "colunas": colunas, "colunas_pessoais": possiveis_pessoais(colunas),
            "url": f"/api/v1/documents/{doc.id}/file?download=1",
        })
    proximo = None
    if len(linhas) > limite:
        doc, _sg, alterado = linhas[limite - 1]
        proximo = f"{_iso(alterado)}|{doc.id}"
    return {"itens": itens, "proximo": proximo}


def _data(texto: str) -> datetime:
    """ISO 8601; sem fuso = UTC. Aceita o '+' que a URL transforma em espaco."""
    d = datetime.fromisoformat(texto.strip().replace(" ", "+").replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
