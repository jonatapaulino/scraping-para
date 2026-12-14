"""Agenda mensal das fontes: roda uma vez por mes, e a diaria continua todo dia. Com banco."""
from datetime import datetime, timezone

from app import routers, tasks
from app.database import SessionLocal, init_db
from app.models import JobStatus, ScrapingJob, Secretaria
from app.schemas import SecretariaUpdate

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


init_db()
disparos = []
tasks.start_coleta_job = lambda s, sec: disparos.append(sec.sigla)
with SessionLocal() as s:
    mensal = Secretaria(sigla="MENSAL_T", url_base="https://x.gov.br", tipo="coleta", coleta_json="{}")
    diaria = Secretaria(sigla="DIARIA_T", url_base="https://y.gov.br", tipo="coleta", coleta_json="{}")
    s.add_all([mensal, diaria])
    s.commit()
    check(diaria.agenda_frequencia == "diaria", "fonte nova nasce diaria")
    routers.update_secretaria(mensal.id, SecretariaUpdate(agendada=True, agenda_hora="06:00",
                                                          agenda_frequencia="mensal"), s)
    routers.update_secretaria(diaria.id, SecretariaUpdate(agendada=True, agenda_hora="06:00"), s)
    for sec in (mensal, diaria):
        sec.agendada_em = utc(2030, 1, 1)
        # as duas rodaram no dia 10/03 (10h UTC = 07h em Belem)
        s.add(ScrapingJob(secretaria_id=sec.id, status=JobStatus.COMPLETED, tipo="coleta",
                          started_at=utc(2030, 3, 10, 10)))
    s.commit()


def roda(quando):
    disparos.clear()
    tasks.dispatch_agendadas(quando.isoformat())
    return sorted(disparos)


check(roda(utc(2030, 3, 11, 12)) == ["DIARIA_T"], "no mesmo mes so a diaria volta")
check(roda(utc(2030, 4, 1, 8)) == [], "dia 1 antes da hora: nada")
check(roda(utc(2030, 4, 1, 12)) == ["DIARIA_T", "MENSAL_T"], "mes novo: a mensal volta")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
