"""Fase 3: catalogo e exportacao incremental. Com banco."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from app import catalogo, routers, storage, tasks
from app.database import SessionLocal, init_db
from app.models import Documento, DownloadStatus, JobStatus, ScrapingJob, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


check(catalogo.possiveis_pessoais(["NOME", "nome_servidor", "CPF", "MUNIC_RES_NOME", "orgao", "nome_orgao", "valor", "e-mail"])
      == ["NOME", "nome_servidor", "CPF", "e-mail"], "aviso de dado pessoal pelo nome da coluna (municipio e orgao nao)")

init_db()
ontem = datetime.now(timezone.utc) - timedelta(days=1)
antes = datetime.now(timezone.utc) - timedelta(days=30)
storage.salvar_bytes("﻿mes;nome_servidor;valor\n1;a;2\n".encode("utf-8"), "SESPA/folha/a.csv")
storage.salvar_bytes(b"UF,SEXO\nPA,1\n", "PA/datasus_sih/b.csv")
storage.salvar_bytes(b"%PDF-x", "SESPA/x.pdf")
with SessionLocal() as s:
    t = tasks.get_or_create_transparencia(s)
    sec = Secretaria(sigla="SESPA_T", url_base="https://x.pa.gov.br", tipo="crawl")
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=t.id, status=JobStatus.COMPLETED, tipo="folha")
    s.add(job)
    s.flush()

    def doc(sec_id, url, caminho, quando, status=DownloadStatus.SUCCESS):
        d = Documento(secretaria_id=sec_id, job_id=job.id, url_origem=url, minio_path=caminho, tamanho_bytes=10,
                      status_download=status, downloaded_at=quando, alterado_em=quando)
        s.add(d)
        s.flush()
        return d.id

    a = doc(t.id, "transparencia://folha/2025/01/SESPA", "raw-docs/SESPA/folha/a.csv", antes)
    b = doc(t.id, "transparencia://datasus_sih/2024/01/PA", "raw-docs/PA/datasus_sih/b.csv", ontem)
    c = doc(sec.id, "https://x.pa.gov.br/2023/rel.pdf", "raw-docs/SESPA/x.pdf", ontem + timedelta(minutes=1))
    doc(sec.id, "https://x.pa.gov.br/falhou.pdf", "raw-docs/SESPA/y.pdf", ontem, DownloadStatus.FAILED)
    s.commit()

from sqlalchemy import event, text

from app.database import engine

with engine.connect() as conn:
    check(conn.execute(text("select 1 from pg_indexes where indexname = 'ix_documento_alterado'")).first() is not None,
          "indice pela data de mudanca criado")
consultas = []
event.listen(engine, "before_cursor_execute", lambda *a: consultas.append(1))
routers._CACHE_CURTO.clear()
with SessionLocal() as s:
    r = {x["fonte"]: x for x in routers.catalogo_resumo(s)}
check(len(consultas) <= 2, f"o resumo usa 2 consultas, nao uma por fonte ({len(consultas)})")
check(set(r) == {"folha", "datasus_sih", "SESPA_T"} and r["folha"]["arquivos"] == 1 and r["SESPA_T"]["arquivos"] == 1,
      f"resumo por fonte, so o que deu certo ({sorted(r)})")
check(r["folha"]["colunas"] == ["mes", "nome_servidor", "valor"] and r["folha"]["colunas_pessoais"] == ["nome_servidor"],
      f"colunas do CSV (separador ; e BOM) e aviso de dado pessoal ({r['folha']['colunas']})")
check(r["datasus_sih"]["colunas"] == ["UF", "SEXO"] and r["SESPA_T"]["colunas"] == [], "PDF nao tem colunas")

with SessionLocal() as s:
    tudo = catalogo.arquivos(s)
ids = [i["id"] for i in tudo["itens"]]
check(ids == [str(a), str(b), str(c)] and tudo["proximo"] is None, "todos, do mais antigo para o mais novo")
i = tudo["itens"][1]
check(i["fonte"] == "datasus_sih" and i["periodo"] == "2024-01" and i["orgao"] == "PA" and i["url"].endswith(f"{b}/file?download=1"),
      f"item com fonte, periodo, orgao e endereco para baixar ({i})")
check(tudo["itens"][2]["periodo"] == "2023" and tudo["itens"][2]["orgao"] == "SESPA_T", "PDF de portal: ano do endereco e a sigla")

with SessionLocal() as s:
    p1 = catalogo.arquivos(s, limite=2)
    p2 = catalogo.arquivos(s, limite=2, apos=p1["proximo"].replace("+", " "))  # como chega pela URL
check([x["id"] for x in p1["itens"] + p2["itens"]] == ids and p2["proximo"] is None, "paginas sem repetir nem pular")
with SessionLocal() as s:
    d = catalogo.arquivos(s, desde=(ontem - timedelta(hours=1)).isoformat())
check([x["id"] for x in d["itens"]] == [str(b), str(c)], "'desde' traz so o que mudou depois")
with SessionLocal() as s:
    check([x["id"] for x in catalogo.arquivos(s, fonte="folha")["itens"]] == [str(a)], "filtro por fonte")
    check([x["id"] for x in catalogo.arquivos(s, fonte="SESPA_T")["itens"]] == [str(c)], "filtro pela sigla do portal")
for ruim in ({"desde": "ontem"}, {"apos": "semcursor"}):
    try:
        with SessionLocal() as s:
            routers.catalogo_arquivos(None, ruim.get("desde"), ruim.get("apos"), 200, s)
        check(False, f"parametro invalido deveria dar 400: {ruim}")
    except HTTPException as e:
        check(e.status_code == 400, f"parametro invalido: 400 ({list(ruim)})")

# recoletar sem mudanca nao conta como novidade; conteudo novo conta
tasks.config.DOWNLOAD_DELAY_SECONDS = 0
with SessionLocal() as s:
    s.get(Documento, b).status_download = DownloadStatus.PENDING
    s.commit()
    tasks._fecha_documento(s, b, None, status_download=DownloadStatus.SUCCESS, downloaded_at=datetime.now(timezone.utc),
                           alterado_em=ontem)
with SessionLocal() as s:
    check(abs((s.get(Documento, b).alterado_em - ontem).total_seconds()) < 1, "sem mudanca: a data de alteracao fica")
    tasks._fecha_documento(s, b, None, status_download=DownloadStatus.SUCCESS, downloaded_at=datetime.now(timezone.utc))
with SessionLocal() as s:
    check(s.get(Documento, b).alterado_em > ontem + timedelta(hours=1), "conteudo novo: a data de alteracao avanca")

# a coleta de dataset, de ponta a ponta: recoletar o mesmo conteudo preserva a data
spec = tasks.transparencia.DATASETS["folha"]
linhas = [{"mes": "1", "valor": "2"}]
tasks.transparencia.DATASETS["folha"] = replace(spec, iter_rows=lambda rec, sg: iter(linhas), iter_docs=None)
with SessionLocal() as s:
    n = Documento(secretaria_id=a and s.get(Documento, a).secretaria_id, job_id=s.get(Documento, a).job_id,
                  url_origem="transparencia://folha/2025/02/SESPA", status_download=DownloadStatus.PENDING)
    s.add(n)
    s.commit()
    novo, job_id = n.id, n.job_id
payload = {"dataset": "folha", "recorte": {"ano": 2025, "mes": 2}, "orgao": "SESPA", "job_id": str(job_id), "documento_id": str(novo)}
tasks.fetch_dataset_mes.run(dict(payload))
with SessionLocal() as s:
    primeira = s.get(Documento, novo).alterado_em
    s.get(Documento, novo).status_download = DownloadStatus.PENDING
    s.commit()
tasks.fetch_dataset_mes.run(dict(payload))
with SessionLocal() as s:
    d = s.get(Documento, novo)
    check(primeira is not None and d.status_download == DownloadStatus.SUCCESS and d.alterado_em == primeira and d.downloaded_at > primeira,
          f"recoleta igual: baixado de novo, mas 'alterado_em' nao muda ({primeira} / {d.alterado_em})")

raise SystemExit(1 if falhas else 0)
