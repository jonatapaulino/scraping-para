"""Parte que vai esperar para tentar de novo: o painel mostra QUANDO (em vez de parecer travada)."""
import uuid
from datetime import datetime, timedelta, timezone

from app import routers, tasks
from app.database import SessionLocal, init_db
from app.models import Documento, DownloadStatus, JobPending, JobStatus, ScrapingJob, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


class _Retry:
    def __init__(self, when):
        self.when = when


class _Info:
    def __init__(self, when):
        self.exception = _Retry(when)


init_db()
with SessionLocal() as s:
    sec = Secretaria(sigla=f"E{uuid.uuid4().hex[:6]}".upper(), url_base="https://x.pa.gov.br")
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.RUNNING, tipo="teste_espera")
    s.add(job)
    s.flush()
    s.add(JobPending(job_id=job.id, pending=2))
    docs = [Documento(secretaria_id=sec.id, job_id=job.id, status_download=DownloadStatus.PENDING,
                      url_origem=f"transparencia://teste_espera/{i}") for i in range(2)]
    s.add_all(docs)
    s.commit()
    job_id, d1, d2 = job.id, docs[0].id, docs[1].id

tarefa = tasks.DeadLetterTask()
antes = datetime.now(timezone.utc)
tarefa.on_retry(RuntimeError("o site não respondeu a tempo"), "tid", [{"documento_id": str(d1), "job_id": str(job_id)}], {}, _Info(900))
with SessionLocal() as s:
    d = s.get(Documento, d1)
check(d.proxima_tentativa is not None and antes + timedelta(seconds=850) < d.proxima_tentativa < antes + timedelta(seconds=950),
      "espera de 900 s: a proxima tentativa fica marcada para daqui a ~15 min")
check((d.erro or "").startswith("Esperando nova tentativa"), f"motivo registrado: {d.erro}")
check(d.status_download == DownloadStatus.PENDING, "continua pendente (nao virou falha)")

# data exata (ETA) tambem vale
alvo = datetime.now(timezone.utc) + timedelta(minutes=5)
tarefa.on_retry(RuntimeError("x"), "tid", [{"documento_id": str(d2)}], {}, _Info(alvo))
with SessionLocal() as s:
    check(abs((s.get(Documento, d2).proxima_tentativa - alvo).total_seconds()) < 1, "data exata de nova tentativa tambem vale")

# sem documento (unidade de pagina) ou sem tempo: nao quebra nada
tarefa.on_retry(RuntimeError("x"), "tid", [{"job_id": str(job_id)}], {}, _Info(60))
tarefa.on_retry(RuntimeError("x"), "tid", [{"documento_id": str(d1)}], {}, _Info(None))
check(True, "payload sem documento ou sem tempo e ignorado sem erro")

with SessionLocal() as s:
    t = next(x for x in routers.progresso_tarefas(s)["tarefas"] if x["job_id"] == str(job_id))
check(t.get("espera", {}).get("partes") == 2 and t["espera"]["proxima"], f"o painel recebe quantas partes esperam e a proxima hora: {t.get('espera')}")

# a parte que termina deixa de esperar
with SessionLocal() as s:
    tasks._fecha_documento(s, d1, job_id, status_download=DownloadStatus.SUCCESS)
with SessionLocal() as s:
    d = s.get(Documento, d1)
    t = next(x for x in routers.progresso_tarefas(s)["tarefas"] if x["job_id"] == str(job_id))
check(d.proxima_tentativa is None and d.erro is None, "terminou: sem espera marcada e sem o motivo antigo")
check(t["espera"]["partes"] == 1, "so a outra parte segue esperando")

raise SystemExit(1 if falhas else 0)
