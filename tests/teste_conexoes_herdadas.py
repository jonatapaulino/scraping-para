"""Processo-filho do Celery nao pode herdar conexoes do banco do pai (erros esporadicos de conexao)."""
from sqlalchemy import text

from app import tasks
from app.database import SessionLocal, engine, init_db

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


init_db()
with SessionLocal() as s:
    s.execute(text("select 1"))
check(engine.pool.checkedin() >= 1, f"depois de usar o banco, o pool guarda uma conexao aberta ({engine.pool.checkedin()})")

tasks.descarta_conexoes_herdadas()
check(engine.pool.checkedin() == 0, "no processo-filho, as conexoes herdadas sao descartadas")
with SessionLocal() as s:
    check(s.execute(text("select 1")).scalar() == 1, "o filho abre conexao propria e consegue consultar")

engine.dispose()
check(engine.pool.checkedin() == 0, "o processo principal pode largar tudo depois de preparar o banco")

raise SystemExit(1 if falhas else 0)
