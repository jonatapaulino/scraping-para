"""Modo 'arquivos' da coleta: lista (JSON) -> downloads do Drive e do portal."""
import json

from sqlalchemy import select

from app import coleta, tasks
from app.database import SessionLocal, init_db
from app.models import Documento, JobPending, ScrapingJob, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


ID1 = "1MXRHDFEzSQ6NQWzQ0hLmegeFJFAHaPbu"
ID2 = "1PcE2CNmanjxqd0lLa8fWg4x_GPaljAs-"
SHEET = "1GEKYzM_sGBGO56B4QhoM7hGdTUTy0000"
LISTA = [
    {"id": 1, "nome": "LOA 2025", "link": f"https://drive.google.com/file/d/{ID1}/view?usp=sharing"},
    {"id": 2, "nome": "LDO 2025", "link": f"https://drive.google.com/file/d/{ID2}/view"},
    {"id": 2, "nome": "LDO repetida", "link": f"https://drive.google.com/file/d/{ID2}/view"},
    {"id": 3, "nome": "Planilha", "link": f"https://docs.google.com/spreadsheets/d/{SHEET}/edit"},
    {"id": 211, "nome": "Base legal", "link": ""},
    {"id": 212, "nome": "Base legal 2", "link": None},
    {"id": 4, "nome": "SEFA", "link": "http://antigo.sefa.pa.gov.br/index.php/x/1"},
    {"id": 5, "nome": "Pagina", "link": "https://outro.pa.gov.br/pagina"},
    {"nome": "sem id nem link", "link": ""},
]

urls = coleta.urls_de_arquivos(LISTA, "https://api.exemplo.pa.gov.br/documentos?pageNo={page}")
check(len(urls) == 5, f"5 arquivos (sem repetir, sem SEFA nem paginas): {len(urls)}")
check(any(ID1 in u and "download" in u for u in urls), "Drive vira link de download direto")
check(any("spreadsheets" in u and SHEET in u for u in urls), "planilha do Google entra")
check("https://api.exemplo.pa.gov.br/files/DOC-211" in urls, "sem link: arquivo do proprio portal")
check("https://api.exemplo.pa.gov.br/files/DOC-212" in urls, "link None tambem")
check(not any("sefa" in u or "outro.pa" in u for u in urls), "link de outro site fica de fora")
check(coleta.ColetaConfig(url="https://x.pa.gov.br/a", modo="arquivos").modo == "arquivos", "modo aceito na configuracao")

# --- a task: insere os documentos, enfileira e fecha o job quando a fila drena ---
init_db()
enfileirados = []
tasks.download_document.apply_async = lambda args, **kw: enfileirados.append(args[0]["url"])
coleta.buscar_linhas = lambda cfg, pausa=0, avisos=None: iter(LISTA)

with SessionLocal() as s:
    sec = Secretaria(sigla="LISTA_T", url_base="https://api.exemplo.pa.gov.br", tipo="coleta",
                     coleta_json=json.dumps({"url": "https://api.exemplo.pa.gov.br/d?p={page}", "modo": "arquivos"}))
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=sec.id, status="RUNNING", tipo="coleta")
    s.add(job)
    s.flush()
    s.add(JobPending(job_id=job.id, pending=1))
    s.commit()
    sec_id, job_id = sec.id, job.id

cfg = coleta.ColetaConfig(url="https://api.exemplo.pa.gov.br/d?p={page}", modo="arquivos")
tasks._coleta_de_arquivos(job_id, sec_id, "LISTA_T", cfg)
with SessionLocal() as s:
    docs = s.scalars(select(Documento).where(Documento.job_id == job_id)).all()
    pend = s.get(JobPending, job_id).pending
    enc = s.get(ScrapingJob, job_id).total_pdfs_encontrados
check(len(docs) == 5 and len(enfileirados) == 5, f"5 documentos criados e enfileirados ({len(docs)}/{len(enfileirados)})")
check(pend == 5 and enc == 5, f"pendencia = arquivos na fila ({pend}), encontrados {enc}")

# rodar de novo nao duplica nem enfileira o que ja existe
enfileirados.clear()
with SessionLocal() as s:
    j2 = ScrapingJob(secretaria_id=sec_id, status="RUNNING", tipo="coleta")
    s.add(j2)
    s.flush()
    s.add(JobPending(job_id=j2.id, pending=1))
    s.commit()
    j2_id = j2.id
tasks._coleta_de_arquivos(j2_id, sec_id, "LISTA_T", cfg)
with SessionLocal() as s:
    check(not enfileirados, "segunda rodada nao enfileira de novo")
    check(s.get(ScrapingJob, j2_id).status == "COMPLETED", "job sem novidade termina sozinho")
    check(s.get(ScrapingJob, j2_id).ja_existiam == 5, "conta os 5 que ja existiam (painel: '5 ja existiam')")
    check(s.get(ScrapingJob, job_id).ja_existiam == 0, "a 1a rodada nao tinha nada pre-existente")


# --- modo 'pasta': baixa o arquivo como veio (zip), sem exigir PDF; pagina HTML continua sendo recusada ---
import httpx
from app.models import DownloadStatus

ZIP = b"PK\x03\x04" + b"z" * 5000
publicados = {}
tasks._publica_arquivo = lambda tmp, path, size, ct: publicados.__setitem__(path, (size, ct))
tasks.config.DOWNLOAD_DELAY_SECONDS = 0


def servidor(req):
    if req.url.path.endswith(".zip"):
        return httpx.Response(200, content=ZIP, headers={"content-type": "application/zip"})
    return httpx.Response(200, content=b"<!DOCTYPE html><html>login</html>", headers={"content-type": "text/html"})


tasks.http_client.new_client = lambda *a, **k: httpx.Client(transport=httpx.MockTransport(servidor))


def nova_fonte(sigla, modo):
    with SessionLocal() as s:
        sec = Secretaria(sigla=sigla, url_base="https://dados.pa.gov.br", tipo="coleta",
                         coleta_json=json.dumps({"url": "https://dados.pa.gov.br/pub/", "modo": modo}))
        s.add(sec)
        s.flush()
        job = ScrapingJob(secretaria_id=sec.id, status="RUNNING", tipo="coleta")
        s.add(job)
        s.flush()
        s.add(JobPending(job_id=job.id, pending=2))
        docs = []
        for nome in ("base.zip", "pagina.html"):
            d = Documento(secretaria_id=sec.id, job_id=job.id, url_origem=f"https://dados.pa.gov.br/pub/{sigla}/{nome}",
                          status_download=DownloadStatus.PENDING)
            s.add(d)
            s.flush()
            docs.append((d.url_origem, d.id))
        s.commit()
        return job.id, docs


job_p, docs_p = nova_fonte("PASTA_T", "pasta")
for u, did in docs_p:
    tasks.download_document.run({"url": u, "job_id": str(job_p), "documento_id": str(did)})
with SessionLocal() as s:
    zip_doc, html_doc = s.get(Documento, docs_p[0][1]), s.get(Documento, docs_p[1][1])
    check(zip_doc.status_download == DownloadStatus.SUCCESS and zip_doc.tamanho_bytes == len(ZIP), "fonte pasta: o zip e guardado como veio (sem exigir PDF)")
    check(any(p.endswith(".zip") and v[1] == "application/zip" for p, v in publicados.items()), f"...com extensao .zip e tipo application/zip ({list(publicados.items())[:1]})")
    check(html_doc.status_download == DownloadStatus.FAILED and (html_doc.erro or "").startswith(tasks.ERRO_NAO_ARQUIVO), f"...e o link que abre uma pagina e recusado ({html_doc.erro})")
check(tasks.ERRO_NAO_ARQUIVO in tasks.ERROS_PERMANENTES, "pagina no lugar do arquivo e erro permanente (nao adianta repetir)")

# a mesma coisa numa fonte comum (modo arquivos) continua exigindo PDF
job_a, docs_a = nova_fonte("ARQ_T", "arquivos")
tasks.download_document.run({"url": docs_a[0][0], "job_id": str(job_a), "documento_id": str(docs_a[0][1])})
with SessionLocal() as s:
    d = s.get(Documento, docs_a[0][1])
    check(d.status_download == DownloadStatus.SUCCESS, f"zip em fonte comum segue aceito como antes ({d.status_download})")
tasks.download_document.run({"url": docs_a[1][0], "job_id": str(job_a), "documento_id": str(docs_a[1][1])})
with SessionLocal() as s:
    d = s.get(Documento, docs_a[1][1])
    check(d.status_download == DownloadStatus.FAILED and (d.erro or "").startswith(tasks.ERRO_NAO_PDF), "pagina em fonte comum segue recusada como 'Nao e PDF'")

# a task do modo pasta usa a lista de arquivos da pagina (sem passar pelo filtro de Drive/portal)
enfileirados.clear()
coleta.buscar_linhas = lambda cfg, pausa=0, **kw: iter([{"nome": "a.zip", "tipo": "zip", "url": "https://dados.pa.gov.br/pub/a.zip"},
                                                   {"nome": "b.xlsx", "tipo": "xlsx", "url": "https://dados.pa.gov.br/pub/b.xlsx"}])
tasks.download_document.apply_async = lambda args, **kw: enfileirados.append(args[0]["url"])
with SessionLocal() as s:
    jp = ScrapingJob(secretaria_id=sec_id, status="RUNNING", tipo="coleta")
    s.add(jp)
    s.flush()
    s.add(JobPending(job_id=jp.id, pending=1))
    s.commit()
    jp_id = jp.id
tasks._coleta_de_arquivos(jp_id, sec_id, "LISTA_T", coleta.ColetaConfig(url="https://dados.pa.gov.br/pub/", modo="pasta"))
check(sorted(enfileirados) == ["https://dados.pa.gov.br/pub/a.zip", "https://dados.pa.gov.br/pub/b.xlsx"], f"task 'pasta': enfileira cada arquivo da pagina ({enfileirados})")

# --- pasta + disco cheio: o download espera (nao baixa, nao falha) e volta depois ---
job_d, docs_d = nova_fonte("DISCO_T", "pasta")
reenviados, antes = [], len(publicados)
tasks.download_document.apply_async = lambda args, countdown=None, **kw: reenviados.append(countdown)
bloq_original = tasks.guarda_disco.bloqueada
tasks.guarda_disco.bloqueada = lambda *a, **k: True
tasks.download_document.run({"url": docs_d[0][0], "job_id": str(job_d), "documento_id": str(docs_d[0][1])})
tasks.guarda_disco.bloqueada = bloq_original
with SessionLocal() as s:
    d = s.get(Documento, docs_d[0][1])
    check(d.status_download == DownloadStatus.PENDING and d.proxima_tentativa is not None and "espaço em disco" in (d.erro or ""),
          f"disco cheio: o documento fica esperando, com aviso ({d.status_download})")
check(reenviados == [900] and len(publicados) == antes, f"...reagenda em 15 min e nao grava nada ({reenviados})")

raise SystemExit(1 if falhas else 0)
