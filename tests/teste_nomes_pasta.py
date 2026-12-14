"""Nome dos arquivos de fontes 'pasta' e links do gov.br. Com banco (usa a pasta temporaria do rodar.py)."""
import json

from app import coleta, storage, tasks
from app.database import SessionLocal, init_db
from app.models import Documento, DownloadStatus, JobStatus, ScrapingJob, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


G = "https://www.gov.br/x/bases/ciclo-2025.csv/@@download/file"
check(tasks._filename_from_url(G) == "ciclo-2025.csv", f"nome antes do sufixo do gov.br ({tasks._filename_from_url(G)})")
check(tasks._minio_path("A", "ftp://h/x/CAGEDMOV202001.7z").endswith(".7z"), ".7z nao vira .pdf")
check(tasks._minio_path("A", "ftp://h/x/DENGBR15.dbc").endswith(".dbc"), ".dbc nao vira .pdf")
item = coleta.listar_arquivos(coleta.ColetaConfig(url=G, modo="pasta"))
check(item[0]["nome"] == "ciclo-2025.csv" and item[0]["url"] == G, f"link direto do gov.br e reconhecido ({item})")

init_db()
URL = "ftp://ftp.x.gov.br/a/CAGEDMOV202001.7z"
velho = "raw-docs/caged_t/2020/doc-11111111.pdf"
storage.salvar_bytes(b"7z-conteudo", storage.chave(velho))
with SessionLocal() as s:
    sec = Secretaria(sigla="CAGED_T", url_base="ftp://ftp.x.gov.br/a/", tipo="coleta",
                     coleta_json=json.dumps({"url": "ftp://ftp.x.gov.br/a/", "modo": "pasta"}))
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.COMPLETED, tipo="coleta")
    s.add(job)
    s.flush()
    d = Documento(secretaria_id=sec.id, job_id=job.id, url_origem=URL, minio_path=velho, tamanho_bytes=11,
                  status_download=DownloadStatus.SUCCESS)
    s.add(d)
    s.commit()
    did = d.id

check(tasks.corrige_nomes_de_pasta() == 1, "renomeia o arquivo gravado com nome errado")
with SessionLocal() as s:
    novo = s.get(Documento, did).minio_path
check(novo.endswith(".7z") and "CAGEDMOV202001" in novo, f"com o nome verdadeiro ({novo})")
check(storage.existe(storage.chave(novo)) and not storage.existe(storage.chave(velho)), "o arquivo mudou de lugar no disco")
check(tasks.corrige_nomes_de_pasta() == 0, "rodar de novo nao muda nada")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
