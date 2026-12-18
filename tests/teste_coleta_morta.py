"""Coleta de fonte que esgota as tentativas fica registrada como falha. Com banco."""
from sqlalchemy import select

from app import broker, tasks
from app.database import SessionLocal, init_db
from app.models import Documento, DownloadStatus, JobPending, JobStatus, ScrapingJob, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


init_db()
broker.send_to_dead = lambda *a, **k: True
with SessionLocal() as s:
    sec = Secretaria(sigla="MORTA_T", url_base="https://x.gov.br", tipo="coleta", coleta_json="{}")
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.RUNNING, tipo="coleta")
    s.add(job)
    s.flush()
    s.add(JobPending(job_id=job.id, pending=1))
    s.commit()
    job_id, sec_id = job.id, sec.id

tasks.coletar_fonte.on_failure(ConnectionError("site caiu"), "t1",
                               [{"job_id": str(job_id), "secretaria_id": str(sec_id)}], {}, None)
with SessionLocal() as s:
    docs = s.execute(select(Documento).where(Documento.job_id == job_id)).scalars().all()
    check(len(docs) == 1 and docs[0].status_download == DownloadStatus.FAILED and "site caiu" in (docs[0].erro or ""),
          f"a falha fica registrada com o motivo ({[d.erro for d in docs]})")
    check(s.get(ScrapingJob, job_id).status in (JobStatus.COMPLETED, JobStatus.FAILED), "e a tarefa nao fica presa (sem arquivo nenhum, fecha como falha)")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
