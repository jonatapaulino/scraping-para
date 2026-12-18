"""Fila com duas faixas (diarios na frente) e reconciliador que nao mata coleta grande em andamento."""
import uuid
from datetime import datetime, timedelta, timezone

from app import config, tasks
from app.database import SessionLocal, init_db
from app.models import ColetaFila, Documento, DownloadStatus, JobPending, JobStatus, ScrapingJob, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


init_db()
pedidos = []
tasks.discover_dataset.apply_async = lambda args: pedidos.append(args[0])  # sem broker


def item(dataset, prioridade):
    with SessionLocal() as s:
        i = ColetaFila(dataset=dataset, ano_ini=2026, mes_ini=1, ano_fim=2026, mes_fim=12, prioridade=prioridade)
        s.add(i)
        s.commit()
        return i.id


def status(item_id):
    with SessionLocal() as s:
        return s.get(ColetaFila, item_id).status


# --- uma coleta manual enorme rodando nao segura a automatica ---
manual = item("folha", False)
tasks.avancar_fila()
manual2 = item("receitas", False)
auto = item("despesas", True)
auto2 = item("empenhos", True)
tasks.avancar_fila()
check(status(manual) == "RODANDO" and status(auto) == "RODANDO", "a automatica comeca mesmo com uma manual rodando")
check(status(manual2) == "AGUARDANDO" and status(auto2) == "AGUARDANDO", "cada faixa roda uma por vez")
check([p["prioridade"] for p in pedidos] == [False, True],
      f"so a automatica vai marcada como prioritaria: {[p['prioridade'] for p in pedidos]}")
with SessionLocal() as s:
    s.get(ScrapingJob, s.get(ColetaFila, auto).job_id).status = JobStatus.COMPLETED
    s.commit()
tasks.avancar_fila()
check(status(auto) == "CONCLUIDA" and status(auto2) == "RODANDO" and status(manual) == "RODANDO",
      "termina uma automatica, entra a proxima automatica; a manual segue")

# --- reconciliador: parte esperando a vez numa coleta que anda NAO e tarefa perdida ---
velho = datetime.now(timezone.utc) - timedelta(hours=20)


def monta(com_download_recente, espera_recente=False):
    with SessionLocal() as s:
        sec = Secretaria(sigla=f"P{uuid.uuid4().hex[:6]}".upper(), url_base="http://x/")
        s.add(sec)
        s.flush()
        job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.RUNNING)
        s.add(job)
        s.flush()
        s.add(JobPending(job_id=job.id, pending=1,
                         atividade_em=datetime.now(timezone.utc) if com_download_recente else velho))
        esperando = Documento(secretaria_id=sec.id, job_id=job.id, url_origem=f"x://{uuid.uuid4()}",
                              status_download=DownloadStatus.PENDING, created_at=velho,
                              proxima_tentativa=(datetime.now(timezone.utc) + timedelta(minutes=10)) if espera_recente else None)
        s.add(esperando)
        if com_download_recente:
            s.add(Documento(secretaria_id=sec.id, job_id=job.id, url_origem=f"x://{uuid.uuid4()}",
                            status_download=DownloadStatus.SUCCESS, created_at=velho,
                            downloaded_at=datetime.now(timezone.utc)))
        s.commit()
        return esperando.id


andando, parada, pausada = monta(True), monta(False), monta(False, espera_recente=True)
tasks.broker.queue_depths = lambda: {config.Q_DISCOVERY: 0, config.Q_DOWNLOAD: 0}  # filas vazias: vale o prazo curto
tasks.reconcile_stalled()
with SessionLocal() as s:
    check(s.get(Documento, andando).status_download == DownloadStatus.PENDING,
          "coleta que continua baixando: a parte antiga segue esperando a vez")
    check(s.get(Documento, parada).status_download == DownloadStatus.FAILED,
          "coleta parada: a parte antiga e marcada como perdida (como antes)")

with SessionLocal() as s:
    check(s.get(Documento, pausada).status_download == DownloadStatus.PENDING,
          "parte pausada por falta de espaco (espera marcada ha pouco): nao e dada como perdida")

raise SystemExit(1 if falhas else 0)
