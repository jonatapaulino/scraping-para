"""Reprocessar pelo painel: refaz o CSV de uma coleta pronta a partir do bruto, sem tocar no FTP. Com banco."""
from fastapi import HTTPException

from app import bruto, datasus, routers, storage, tasks
from app.database import SessionLocal, init_db
from app.models import Documento, DownloadStatus, JobStatus, ScrapingJob

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


def proibido(*a, **k):
    raise AssertionError("reprocessar nao pode tocar no FTP")


init_db()
datasus._arquivos = datasus._baixa = datasus._info = datasus._ftp = proibido
datasus._municipios = lambda: {"150140": "Belém - PA"}
datasus.dbc_para_dbf = lambda dados: dados
datasus.linhas_dbf = lambda dbf: iter([{"SEXO": "1", "CONTEUDO": dbf.decode()}])
tasks.config.DOWNLOAD_DELAY_SECONDS = 0
enviados = []
tasks.fetch_dataset_mes.apply_async = lambda args, **k: enviados.append(dict(args[0]))

bruto.guardar("datasus_sih", {"uf": "PA", "ano": 2024, "mes": 1, "nome": "RDPA2401.dbc"}, b"original", None, "ftp://x/y")
with SessionLocal() as s:
    sec = tasks.get_or_create_transparencia(s)
    job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.COMPLETED, tipo="datasus_sih")
    s.add(job)
    s.flush()
    ids = []
    for mes in ("01", "02"):  # 02 foi coletado antes da zona bruta existir
        d = Documento(secretaria_id=sec.id, job_id=job.id, url_origem=f"transparencia://datasus_sih/2024/{mes}/PA",
                      status_download=DownloadStatus.SUCCESS, minio_path=f"raw-docs/PA/antigo-{mes}.csv")
        s.add(d)
        s.flush()
        ids.append(d.id)
    s.commit()

with SessionLocal() as s:
    lista = routers.listar_bruto(s)
check(len(lista) == 1 and lista[0]["arquivos"] == 1 and lista[0]["reprocessaveis"] == 1 and lista[0]["sem_bruto"] == 1,
      f"painel: 1 bruto, 1 coleta pronta para reprocessar e 1 sem bruto ({lista})")

with SessionLocal() as s:
    r = routers.reprocessar("datasus_sih", s)
check(r["itens"] == 1 and r["sem_bruto"] == 1 and len(enviados) == 1 and enviados[0]["reprocessar"] is True,
      f"reprocessar enfileira so o que tem bruto ({r})")
try:
    with SessionLocal() as s:
        routers.reprocessar("datasus_sih", s)
    check(False, "dois reprocessamentos ao mesmo tempo deveria ser recusado")
except HTTPException as e:
    check(e.status_code == 409, "um reprocessamento por vez")

tasks.fetch_dataset_mes.run(enviados[0])
with SessionLocal() as s:
    d = s.get(Documento, ids[0])
    j = s.get(ScrapingJob, d.job_id)
    check(d.status_download == DownloadStatus.SUCCESS and d.minio_path.endswith(".csv"), f"CSV refeito ({d.status_download} {d.erro})")
    csv = storage.caminho(storage.chave(d.minio_path)).read_text(encoding="utf-8-sig")
    check("Masculino" in csv and "original" in csv, "o CSV novo vem do bruto, com as colunas legiveis")
    check(j.tipo == "reprocessar" and j.status == JobStatus.COMPLETED, f"a tarefa de reprocessamento termina ({j.status})")
    check(s.get(Documento, ids[1]).status_download == DownloadStatus.SUCCESS, "a coleta sem bruto nao e tocada")

for slug in ("datasus_cnes_pf", "nao_existe"):
    try:
        with SessionLocal() as s:
            routers.reprocessar(slug, s)
        check(False, f"{slug} nao deveria reprocessar")
    except HTTPException as e:
        check(e.status_code == 404, f"{slug}: sem zona bruta")

raise SystemExit(1 if falhas else 0)
