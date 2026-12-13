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

# --- histerese: pausa em 500, so volta acima de 550 ---
check(not g.deve_pausar(800 * GB, False), "800 GB livres: nao pausa")
check(g.deve_pausar(499 * GB, False), "499 GB livres: pausa")
check(g.deve_pausar(520 * GB, True), "ja pausado, 520 GB: continua pausado (nao liga e desliga)")
check(not g.deve_pausar(551 * GB, True), "ja pausado, 551 GB: volta")
check(not g.deve_pausar(None, False), "sem leitura do disco nao pausa por engano")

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

raise SystemExit(1 if falhas else 0)
