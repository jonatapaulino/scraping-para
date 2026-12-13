"""Vigia: o sistema avisa sozinho quando algo da errado, sem ninguem precisar olhar.

Tres conferencias, todas gravando uma "ocorrencia" (aparece na tela Saude) e, se houver e-mail
configurado, saindo num unico aviso:

  - falhas novas       : documentos que passaram a falhar desde a ultima conferencia (agrupadas por fonte e motivo)
  - fila parada        : coleta "rodando" sem nenhum progresso ha horas, ou fila com itens esperando e ninguem andando
  - fonte fora do ar   : resultado do teste semanal de cada fonte (veja testar_dataset / testar_portal)

A logica fica aqui (sem Celery) para ser testada com banco e sem rede; as tarefas em tasks.py so chamam.
"""
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import config, guarda_disco, http_client, notificacoes, transparencia
from app.models import (
    ColetaFila,
    Documento,
    DownloadStatus,
    FonteSaude,
    Ocorrencia,
    ScrapingJob,
    Secretaria,
)

log = logging.getLogger(__name__)

ESTADO = os.getenv("VIGIA_ESTADO", os.path.join(config.ARQUIVOS_DIR, ".vigia", "estado.json"))
INTERVALO_AVISO_FALHAS = timedelta(hours=1)   # no maximo um aviso de falhas por hora
COLETA_PARADA = timedelta(hours=4)             # "rodando" sem nenhum progresso ha tanto tempo = parada
FILA_SEM_ANDAR = timedelta(minutes=30)         # item esperando, ninguem rodando na faixa dele, ha tanto tempo
GUARDA_OCORRENCIAS = timedelta(days=90)        # ocorrencias mais velhas saem da lista
JANELA_AVISO = timedelta(hours=24)             # nao avisa por e-mail de ocorrencia mais velha que isso
MAX_LINKS_TESTADOS = 400                       # arquivos conferidos (HEAD) por dado, no teste semanal
SEM_MOTIVO = "sem motivo registrado"


# ---------------------------------------------------------------- estado em arquivo

def _le() -> dict:
    try:
        with open(ESTADO, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _grava(dados: dict) -> None:
    try:
        os.makedirs(os.path.dirname(ESTADO), exist_ok=True)
        tmp = ESTADO + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dados, f, ensure_ascii=False)
        os.replace(tmp, ESTADO)
    except OSError:
        log.exception("Nao consegui gravar o estado do vigia")


# ---------------------------------------------------------------- ocorrencias

def registrar(s: Session, tipo: str, titulo: str, detalhe: str | None = None, chave: str | None = None,
              avisada: bool = False) -> Ocorrencia:
    """Grava uma ocorrencia (e apaga as muito antigas, para a tabela nao crescer sem fim)."""
    o = Ocorrencia(tipo=tipo, titulo=titulo[:200], detalhe=detalhe, chave=chave, avisada=avisada)
    s.add(o)
    s.execute(delete(Ocorrencia).where(Ocorrencia.quando < datetime.now(timezone.utc) - GUARDA_OCORRENCIAS))
    s.commit()
    return o


def _fonte_do_documento(url: str, sigla: str) -> str:
    if url.startswith("transparencia://"):
        return url.split("://", 1)[1].split("/", 1)[0]
    return sigla


def _email_configurado(cfg: dict) -> bool:
    return bool(cfg["destinatarios"] and cfg["smtp_host"])


# ---------------------------------------------------------------- falhas novas

def _contagem_de_falhas(s: Session) -> dict[str, int]:
    """{'fonte|motivo': quantidade} dos documentos que estao com falha agora."""
    cont: dict[str, int] = {}
    linhas = s.execute(
        select(Documento.url_origem, Documento.erro, Secretaria.sigla)
        .join(Secretaria, Secretaria.id == Documento.secretaria_id)
        .where(Documento.status_download == DownloadStatus.FAILED)
        .limit(100000)
    ).all()
    for url, erro, sigla in linhas:
        chave = f"{_fonte_do_documento(url, sigla)}|{(erro or SEM_MOTIVO)[:90]}"
        cont[chave] = cont.get(chave, 0) + 1
    return cont


def conferir_falhas(s: Session, agora: datetime | None = None) -> str:
    """Compara as falhas de agora com as da ultima conferencia e registra o que AUMENTOU.
    Na primeira conferencia so memoriza (o que ja falhava antes nao e novidade). No maximo uma
    ocorrencia de falhas por hora: se ainda nao deu a hora, nao memoriza e a proxima conferencia pega."""
    agora = agora or datetime.now(timezone.utc)
    atual = _contagem_de_falhas(s)
    estado = _le()
    antes = estado.get("falhas")
    if antes is None:
        _grava({**estado, "falhas": atual})
        return "primeira conferencia"
    novas = {k: n - antes.get(k, 0) for k, n in atual.items() if n > antes.get(k, 0)}
    if not novas:
        if atual != antes:  # diminuiu (refeitas ou descartadas): memoriza, para o proximo aumento aparecer
            _grava({**estado, "falhas": atual})
        return "sem falhas novas"
    ultimo = s.execute(select(func.max(Ocorrencia.quando)).where(Ocorrencia.tipo == "falha")).scalar()
    if ultimo and agora - ultimo < INTERVALO_AVISO_FALHAS:
        return "aguardando o intervalo entre avisos"
    total = sum(novas.values())
    linhas = []
    for chave, n in sorted(novas.items(), key=lambda kv: -kv[1])[:15]:
        fonte, _, motivo = chave.partition("|")
        linhas.append(f"• {fonte}: {n} nova(s) — {motivo} (total agora: {atual[chave]})")
    if len(novas) > 15:
        linhas.append(f"… e mais {len(novas) - 15} grupo(s) de falha")
    registrar(s, "falha", f"{total} falha(s) nova(s) em {len({k.split('|')[0] for k in novas})} fonte(s)", "\n".join(linhas))
    _grava({**estado, "falhas": atual})
    return f"{total} falha(s) nova(s)"


# ---------------------------------------------------------------- fila parada

def _ultima_atividade(s: Session, item: ColetaFila) -> datetime | None:
    """Ultimo sinal de vida de um item da fila: arquivo baixado, documento criado ou o proprio inicio."""
    marcas = [item.iniciada_em]
    if item.job_id:
        job = s.get(ScrapingJob, item.job_id)
        if job is not None:
            marcas.append(job.started_at)
        marcas.append(s.execute(
            select(func.max(func.coalesce(Documento.downloaded_at, Documento.created_at)))
            .where(Documento.job_id == item.job_id)
        ).scalar())
    marcas = [m for m in marcas if m is not None]
    return max(marcas) if marcas else None


def _esperando_nova_tentativa(s: Session, item: ColetaFila, agora: datetime) -> bool:
    """Tem parte do item marcada para tentar de novo no futuro? Entao esta esperando, nao parado."""
    if not item.job_id:
        return False
    return s.execute(
        select(func.count()).where(Documento.job_id == item.job_id, Documento.status_download == DownloadStatus.PENDING,
                                   Documento.proxima_tentativa > agora)
    ).scalar() > 0


def conferir_fila_parada(s: Session, agora: datetime | None = None) -> list[str]:
    """Avisa (uma vez por item) de coleta rodando sem progresso ha horas e de fila onde ninguem anda.
    Pausa por falta de espaco e espera por nova tentativa NAO contam: sao esperas conhecidas."""
    agora = agora or datetime.now(timezone.utc)
    achados = []
    ja_avisados = set(s.execute(select(Ocorrencia.chave).where(Ocorrencia.tipo == "fila_parada")).scalars())
    itens = s.execute(select(ColetaFila).where(ColetaFila.status.in_(("RODANDO", "AGUARDANDO"))).order_by(ColetaFila.id)).scalars().all()
    rodando_por_faixa = {bool(i.prioridade) for i in itens if i.status == "RODANDO"}
    for item in itens:
        pausada = guarda_disco.bloqueada(bool(item.prioridade))
        nome = item.dataset
        if item.status == "RODANDO":
            ultima = _ultima_atividade(s, item)
            if pausada or ultima is None or agora - ultima < COLETA_PARADA or _esperando_nova_tentativa(s, item, agora):
                continue
            chave = f"fila:{item.id}:rodando"
            horas = int((agora - ultima).total_seconds() // 3600)
            titulo = f"Coleta parada: {nome} (item {item.id}) sem progresso há {horas} h"
            detalhe = "Está como 'rodando' mas nenhum arquivo foi baixado desde então. Veja em Painel > tarefas; se os trabalhadores estiverem fora do ar, o sistema precisa ser reiniciado."
        else:
            if bool(item.prioridade) in rodando_por_faixa or pausada or agora - item.criada_em < FILA_SEM_ANDAR:
                continue
            chave = f"fila:{item.id}:aguardando"
            titulo = f"Fila sem andar: {nome} (item {item.id}) espera há mais de 30 min e nada está rodando"
            detalhe = "A fila passa para o próximo item sozinha a cada minuto. Se isso não aconteceu, o trabalhador de controle pode estar fora do ar."
        if chave in ja_avisados:
            continue
        registrar(s, "fila_parada", titulo, detalhe, chave=chave)
        achados.append(titulo)
    return achados


# ---------------------------------------------------------------- aviso por e-mail

def enviar_pendentes(s: Session, agora: datetime | None = None) -> str:
    """Manda UM e-mail com todas as ocorrencias ainda nao avisadas (das ultimas 24 h).
    Sem e-mail configurado nao marca nada: ficam na tela e saem quando o e-mail for configurado."""
    agora = agora or datetime.now(timezone.utc)
    cfg = notificacoes.carregar()
    if not _email_configurado(cfg):
        return "sem e-mail configurado"
    pend = s.execute(
        select(Ocorrencia).where(Ocorrencia.avisada.is_(False), Ocorrencia.quando > agora - JANELA_AVISO)
        .order_by(Ocorrencia.quando)
    ).scalars().all()
    if not pend:
        return "nada a avisar"
    assunto = pend[0].titulo if len(pend) == 1 else f"{len(pend)} ocorrências no coletor"
    corpo = []
    for o in pend:
        corpo.append(f"{o.titulo}\n{o.detalhe or ''}".strip())
    painel = (cfg.get("url_painel") or "").rstrip("/")
    if painel:
        corpo.append(f"Detalhes em: {painel}/ui#saude")
    try:
        notificacoes.enviar(cfg, f"[Coletor] {assunto}", "\n\n".join(corpo))
    except Exception:
        log.exception("Aviso de ocorrencias por e-mail falhou (tenta de novo na proxima conferencia)")
        return "falhou"
    for o in pend:
        o.avisada = True
    s.commit()
    return f"avisou {len(pend)}"


# ---------------------------------------------------------------- saude das fontes

def _head(url: str) -> str | None:
    """None se o arquivo responde; senao o motivo curto. Uma tentativa de repeticao para falha de rede."""
    ultimo = "sem resposta"
    for tentativa in (1, 2):
        try:
            with http_client.new_client(url, timeout=25) as c:
                r = c.head(url)
                if r.status_code in (405, 501):  # o servidor nao aceita HEAD: pede so o comeco do arquivo
                    with c.stream("GET", url) as g:
                        return None if g.status_code < 400 else f"HTTP {g.status_code}"
                return None if r.status_code < 400 else f"HTTP {r.status_code}"
        except Exception as exc:
            ultimo = (str(exc) or type(exc).__name__)[:80]
            time.sleep(2 * tentativa)
    return ultimo


def testar_dataset(slug: str) -> tuple[bool, str]:
    """Confere um dado aberto: lista de periodos, orgaos do periodo mais recente e, nos espelhos de
    arquivos com links (INEP), se cada link responde. Devolve (ok, detalhe)."""
    spec = transparencia.DATASETS.get(slug)
    if spec is None:
        return False, "dado não existe mais no sistema"
    try:
        periodos = spec.list_periods()
    except Exception as exc:
        return False, f"não consegui listar os períodos: {(str(exc) or type(exc).__name__)[:160]}"
    if not periodos and spec.granularity != "snapshot":
        return False, "a lista de períodos veio vazia (o site pode ter mudado)"
    if periodos:
        # o mes corrente costuma aparecer na lista antes de ter dado publicado (0 orgaos): olha os 3
        # periodos mais recentes e so reclama se NENHUM deles tem orgaos
        problema = None
        for p in reversed(periodos[-3:]):
            rotulo = f"{p.get('ano')}" + (f"-{p['mes']:02d}" if p.get("mes") else "")
            try:
                if spec.list_orgaos(p.get("ano"), p.get("mes")):
                    problema = None
                    break
                problema = problema or f"nenhum órgão na lista de {rotulo} (o site pode ter mudado)"
            except Exception as exc:
                problema = problema or f"não consegui listar os órgãos de {rotulo}: {(str(exc) or type(exc).__name__)[:160]}"
        if problema:
            return False, problema
    # espelhos com lista de links vinda de uma pagina (INEP): o link pode existir na pagina e dar 404
    from app import espelho
    if spec.bruto and espelho.FONTES.get(slug, {}).get("paginas"):
        recortes = periodos or [{}]
        urls, vistos = [], set()
        try:
            for r in recortes:
                for d in spec.iter_docs(r, None):
                    if d["url"] not in vistos:
                        vistos.add(d["url"])
                        urls.append((d["url"], d["nome"]))
        except Exception as exc:
            return False, f"não consegui listar os arquivos: {(str(exc) or type(exc).__name__)[:160]}"
        if not urls:
            return False, "a página não lista nenhum arquivo (o site pode ter mudado)"
        quebrados = []
        for url, nome in urls[:MAX_LINKS_TESTADOS]:
            motivo = _head(url)
            if motivo:
                quebrados.append(f"{nome} ({motivo})")
        if quebrados:
            resto = f" e mais {len(quebrados) - 5}" if len(quebrados) > 5 else ""
            return False, f"{len(quebrados)} de {len(urls)} link(s) não responde(m): " + "; ".join(quebrados[:5]) + resto
        return True, f"{len(urls)} link(s) de arquivos respondem"
    if periodos:
        return True, f"{len(periodos)} período(s); o mais recente é {periodos[-1].get('ano')}"
    return True, "responde (dado sem lista de períodos)"


def testar_portal(url: str) -> tuple[bool, str]:
    """Confere que a pagina inicial de um portal responde."""
    if not url.lower().startswith(("http://", "https://")):
        return True, "sem endereço web para testar"
    try:
        with http_client.new_client(url, timeout=30) as c, c.stream("GET", url) as r:
            if r.status_code >= 400:
                return False, f"o site respondeu HTTP {r.status_code}"
            return True, f"responde (HTTP {r.status_code})"
    except Exception as exc:
        return False, f"não respondeu: {(str(exc) or type(exc).__name__)[:160]}"


def guardar_teste(s: Session, chave: str, nome: str, ok: bool, detalhe: str, agora: datetime | None = None) -> None:
    """Grava o resultado. Mudanca de situacao (ou fonte que ja nasce quebrada) vira ocorrencia."""
    agora = agora or datetime.now(timezone.utc)
    f = s.get(FonteSaude, chave)
    if f is None:
        s.add(FonteSaude(chave=chave, nome=nome, ok=ok, detalhe=detalhe, testada_em=agora, desde=agora))
        s.commit()
        if not ok:
            registrar(s, "fonte", f"Fonte com problema: {nome}", detalhe, chave=chave)
        return
    mudou = f.ok != ok
    f.nome, f.ok, f.detalhe, f.testada_em = nome, ok, detalhe, agora
    if mudou:
        f.desde = agora
    s.commit()
    if mudou:
        if ok:
            registrar(s, "fonte", f"Fonte voltou a funcionar: {nome}", detalhe, chave=chave)
        else:
            registrar(s, "fonte", f"Fonte parou de funcionar: {nome}", detalhe, chave=chave)


def chaves_para_testar(s: Session) -> list[tuple[str, str]]:
    """[(chave, nome)]: todos os dados abertos e todos os portais ativos."""
    lista = [(slug, slug.replace("_", " ")) for slug in transparencia.DATASETS]
    for sigla in s.execute(select(Secretaria.sigla).where(Secretaria.is_ativa.is_(True)).order_by(Secretaria.sigla)).scalars():
        lista.append((f"portal:{sigla}", f"Portal {sigla}"))
    return lista


def testar_chave(chave: str) -> tuple[bool, str]:
    if chave.startswith("portal:"):
        from app.database import SessionLocal
        with SessionLocal() as s:
            url = s.execute(select(Secretaria.url_base).where(Secretaria.sigla == chave.split(":", 1)[1])).scalar()
        if not url:
            return False, "portal não está mais cadastrado"
        return testar_portal(url)
    return testar_dataset(chave)


def _inicio_do_teste(agora: datetime | None = None, grava: bool = False) -> datetime | None:
    e = _le()
    if grava:
        _grava({**e, "teste_iniciado": (agora or datetime.now(timezone.utc)).isoformat()})
    t = e.get("teste_iniciado")
    return datetime.fromisoformat(t) if t else None


def resumo(s: Session) -> dict:
    fontes = s.execute(select(FonteSaude).order_by(FonteSaude.ok, FonteSaude.nome)).scalars().all()
    return {
        "fontes": [{"chave": f.chave, "nome": f.nome, "ok": f.ok, "detalhe": f.detalhe,
                    "testada_em": f.testada_em.isoformat(), "desde": f.desde.isoformat()} for f in fontes],
        "com_problema": sum(1 for f in fontes if not f.ok),
        "ultimo_teste": max((f.testada_em for f in fontes), default=None),
        "teste_iniciado": _inicio_do_teste(),
    }


def ocorrencias_recentes(s: Session, limite: int = 60) -> list[dict]:
    rows = s.execute(select(Ocorrencia).order_by(Ocorrencia.quando.desc()).limit(limite)).scalars().all()
    return [{"id": o.id, "quando": o.quando.isoformat(), "tipo": o.tipo, "titulo": o.titulo,
             "detalhe": o.detalhe, "avisada": o.avisada} for o in rows]

