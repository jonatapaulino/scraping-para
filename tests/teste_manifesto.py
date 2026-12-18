"""Manifesto por fonte. Com banco (usa a pasta temporaria do rodar.py)."""
import json

from fastapi.testclient import TestClient

from app.database import SessionLocal, init_db
from app.main import app
from app.manifesto import _sem_segredo
from app.models import Documento, DownloadStatus, JobStatus, ScrapingJob, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


check(_sem_segredo("https://u:s3nha@x.gov.br/a?token=abc&ano=2025") == "https://x.gov.br/a?token=***&ano=2025",
      "esconde senha e token do endereco")
check(_sem_segredo("https://x.gov.br/a?p={page}") == "https://x.gov.br/a?p={page}", "endereco comum fica igual")

init_db()
with SessionLocal() as s:
    sec = Secretaria(sigla="MANIF_T", url_base="https://x.gov.br/", tipo="coleta", coleta_json=json.dumps(
        {"url": "https://x.gov.br/dados", "modo": "pasta", "cabecalhos": "Authorization: Bearer segredo123"}))
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.COMPLETED, tipo="coleta")
    s.add(job)
    s.flush()
    for i, st in enumerate((DownloadStatus.SUCCESS, DownloadStatus.FAILED)):
        s.add(Documento(secretaria_id=sec.id, job_id=job.id, url_origem=f"https://x.gov.br/2024/a{i}.zip",
                        minio_path=f"raw-docs/manif_t/2024/a{i}.zip", tamanho_bytes=10, status_download=st))
    s.commit()

c = TestClient(app, base_url="http://localhost:8000")
r = c.get("/api/v1/manifesto", params={"sigla": "manif_t"})
f = r.json()["fontes"][0]
check(r.status_code == 200 and "manifest-manif_t.json" in r.headers["content-disposition"], "baixa o arquivo da fonte")
check(f["modo_coleta"] == "microdado" and f["anos_nos_nomes"] == [2024], f"modo e anos ({f['modo_coleta']})")
check(len(f["arquivos"]) == 1 and f["arquivos"][0]["nome"] == "a0.zip", "so os arquivos que vieram")
check("segredo123" not in r.text, "token do cabecalho nao aparece")
check(c.get("/api/v1/manifesto", params={"sigla": "NAO_HA"}).status_code == 404, "fonte inexistente: 404")
check(any(x["fonte"] == "MANIF_T" for x in c.get("/api/v1/manifesto").json()["fontes"]), "sem sigla: todas")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
