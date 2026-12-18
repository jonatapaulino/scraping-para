"""Fonte 'pasta': arquivo atualizado no site sem mudar de nome e baixado de novo. Com banco."""
import json
from datetime import datetime, timedelta, timezone

from app import tasks
from app.database import SessionLocal, init_db
from app.models import Documento, DownloadStatus, JobStatus, ScrapingJob, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


init_db()
agora = datetime.now(timezone.utc)
NOMES = ("igual", "tamanho", "data", "mudo", "falhou")
U = {n: f"https://x.gov.br/a/{n}.csv" for n in NOMES}
with SessionLocal() as s:
    sec = Secretaria(sigla="MUDOU_T", url_base="https://x.gov.br/a", tipo="coleta",
                     coleta_json=json.dumps({"url": "https://x.gov.br/a", "modo": "pasta"}))
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.COMPLETED, tipo="coleta")
    s.add(job)
    s.flush()
    for n in NOMES:
        s.add(Documento(secretaria_id=sec.id, job_id=job.id, url_origem=U[n], minio_path=f"raw-docs/mudou_t/{n}.csv",
                        tamanho_bytes=10, downloaded_at=agora,
                        status_download=DownloadStatus.FAILED if n == "falhou" else DownloadStatus.SUCCESS))
    s.commit()
    sid = sec.id

antes, depois = agora - timedelta(days=1), agora + timedelta(days=1)
RESPOSTAS = {U["igual"]: (10, antes), U["tamanho"]: (11, antes), U["data"]: (10, depois), U["mudo"]: (None, None)}
tasks._cabecalho_remoto = lambda url: RESPOSTAS[url]
mudados = tasks._arquivos_mudados(sid, list(U.values()))
check(mudados == {U["tamanho"], U["data"], U["falhou"]}, f"so os que mudaram ou falharam ({sorted(mudados)})")

# a coleta poe os mudados na fila, no mesmo registro
fila = []
tasks.download_document.apply_async = lambda args, **kw: fila.append(args[0]["url"])  # as filhas saem por _publica_filhos
tasks.coleta.buscar_linhas = lambda cfg, **k: [{"url": u} for u in U.values()]
with SessionLocal() as s:
    novo = ScrapingJob(secretaria_id=sid, status=JobStatus.RUNNING, tipo="coleta")
    s.add(novo)
    s.flush()
    s.add(tasks.JobPending(job_id=novo.id, pending=1))
    s.commit()
    nid = novo.id
tasks._coleta_de_arquivos(nid, sid, "MUDOU_T", tasks.coleta.ColetaConfig(url="https://x.gov.br/a", modo="pasta"))
check(sorted(fila) == sorted(mudados), f"enfileira so eles ({fila})")
with SessionLocal() as s:
    docs = {d.url_origem: d for d in s.query(Documento).filter_by(secretaria_id=sid)}
    check(len(docs) == 5 and docs[U["data"]].status_download == DownloadStatus.PENDING
          and docs[U["data"]].job_id == nid, "mesmo registro, agora pendente nesta tarefa")
    check(docs[U["igual"]].status_download == DownloadStatus.SUCCESS, "o que nao mudou fica quieto")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
