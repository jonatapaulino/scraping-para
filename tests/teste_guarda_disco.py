"""Guarda de disco: pausa com pouco espaco, volta com folga, diarios so param no limite critico."""
import os
import tempfile

from app import guarda_disco as g
from app import tasks
from app.database import SessionLocal, init_db
from app.models import ColetaFila

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


g.CAMINHO = os.path.join(tempfile.mkdtemp(), "estado.json")
GB = g.GB
g.LIMITE_PAUSA, g.LIMITE_RETOMA, g.LIMITE_CRITICO = 500 * GB, 550 * GB, 100 * GB  # os limites reais deste teste
g.total_bytes = lambda: 4000 * GB  # a maquina de testes tem disco pequeno e a guarda se desligaria: simula o servidor (4 TB)

# --- histerese: pausa em 500, so volta acima de 550 ---
check(not g.deve_pausar(800 * GB, False), "800 GB livres: nao pausa")
check(g.deve_pausar(499 * GB, False), "499 GB livres: pausa")
check(g.deve_pausar(520 * GB, True), "ja pausado, 520 GB: continua pausado (nao liga e desliga)")
check(not g.deve_pausar(551 * GB, True), "ja pausado, 551 GB: volta")
check(not g.deve_pausar(None, False), "sem leitura do disco nao pausa por engano")
check(g.deve_pausar(None, True), "sem leitura do disco, ja pausado: continua pausado (falha de leitura nao libera)")
check(not g.deve_pausar(100 * GB, False, 400 * GB), "disco menor que o limite de retomada: a guarda fica desligada, nao trava tudo")
check(g.deve_pausar(100 * GB, False, 4000 * GB), "disco grande: pausa normalmente")

# --- avaliacao grava o estado e avisa so quando muda ---
r = g.avalia(900 * GB)
check(not r["pausado"] and not r["mudou"], "disco folgado: sem mudanca")
r = g.avalia(400 * GB)
check(r["pausado"] and r["mudou"], "caiu abaixo de 500: pausou e mudou")
r = g.avalia(380 * GB)
check(r["pausado"] and not r["mudou"], "continua pausado: nao avisa de novo")
r = g.avalia(520 * GB)
check(r["pausado"] and not r["mudou"], "520 GB ainda pausado")
r = g.avalia(600 * GB)
check(not r["pausado"] and r["mudou"], "passou de 550: retomou e mudou")

# --- manual para no limite; diario so no critico ---
g.avalia(400 * GB)
check(g.bloqueada(False, 400 * GB), "coleta manual bloqueada com 400 GB")
check(not g.bloqueada(True, 400 * GB), "atualizacao automatica segue com 400 GB (e pequena)")
check(g.bloqueada(True, 80 * GB), "atualizacao automatica tambem para abaixo de 100 GB")
g.avalia(900 * GB)
g.avalia(400 * GB)
r = g.avalia(None)
check(r["pausado"] and not r["mudou"], "leitura do disco falhou com a coleta pausada: segue pausada e NAO avisa que voltou")
g.avalia(900 * GB)

# --- a fila nao inicia item novo quando pausada ---
init_db()
tasks.discover_dataset.apply_async = lambda args: None
with SessionLocal() as s:
    s.add(ColetaFila(dataset="folha", ano_ini=2026, mes_ini=1, ano_fim=2026, mes_fim=12, prioridade=False))
    s.commit()
g.livre_bytes = lambda: 300 * GB
g.avalia(300 * GB)
tasks.avancar_fila()
with SessionLocal() as s:
    st = s.query(ColetaFila).filter_by(dataset="folha").one().status
check(st == "AGUARDANDO", f"pausada por espaco: o item da fila nao comeca ({st})")
g.livre_bytes = lambda: 900 * GB
g.avalia(900 * GB)
tasks.avancar_fila()
with SessionLocal() as s:
    st = s.query(ColetaFila).filter_by(dataset="folha").one().status
check(st == "RODANDO", f"espaco voltou: o item comeca ({st})")

# --- pausa por espaco: reagenda a mesma parte, sem limite de tentativas ---
import uuid  # noqa: E402

from app import config  # noqa: E402
from app.models import Documento, DownloadStatus, JobStatus, ScrapingJob, Secretaria  # noqa: E402

with SessionLocal() as s:
    sec = Secretaria(sigla=f"G{uuid.uuid4().hex[:6]}".upper(), url_base="https://x.pa.gov.br")
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.RUNNING, tipo="teste_guarda")
    s.add(job)
    s.flush()
    doc = Documento(secretaria_id=sec.id, job_id=job.id, status_download=DownloadStatus.PENDING, url_origem="x://guarda/1")
    s.add(doc)
    s.commit()
    doc_id = doc.id
reenvios = []
tasks.fetch_dataset_mes.apply_async = lambda args, **kw: reenvios.append((args, kw))
payload = {"documento_id": str(doc_id), "dataset": "folha"}
tasks._adia_por_disco(payload, doc_id)
tasks._adia_por_disco({**payload, "prioridade": True}, doc_id)
check(reenvios[0] == ([payload], {"countdown": 900}), f"parte manual: reenviada para daqui a 15 min na fila de sempre: {reenvios[0]}")
check(reenvios[1][1] == {"countdown": 900, "queue": config.Q_DISCOVERY}, "parte automatica: reenviada na fila de descoberta")
with SessionLocal() as s:
    d = s.get(Documento, doc_id)
check(d.status_download == DownloadStatus.PENDING and d.proxima_tentativa is not None, "continua pendente, com a proxima conferencia marcada")
check("espaço em disco" in (d.erro or "") and "Retry" not in (d.erro or ""), f"o painel diz o motivo de verdade: {d.erro}")

raise SystemExit(1 if falhas else 0)
