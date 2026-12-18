"""Envio de arquivo pelo painel. Com banco (usa a pasta temporaria do rodar.py)."""
from fastapi.testclient import TestClient

from app import storage
from app.database import SessionLocal, init_db
from app.main import app
from app.models import Documento, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


init_db()
c = TestClient(app, base_url="http://localhost:8000")
BIN = {"Content-Type": "application/octet-stream"}


def envia(sigla, nome, corpo, cab=BIN):
    return c.post("/api/v1/envios", params={"sigla": sigla, "nome": nome}, content=corpo, headers=cab)


r = envia("ips_t", "IPS Brasil 2025 (municípios).xlsx", b"planilha")
check(r.status_code == 201 and r.json()["arquivo"] == "IPS_Brasil_2025_municipios_.xlsx", f"guarda o arquivo ({r.text})")
r2 = envia("IPS_T", "IPS Brasil 2025 (municípios).xlsx", b"planilha nova")
check(r2.status_code == 201 and r2.json()["substituiu"], "mesmo nome substitui")
with SessionLocal() as s:
    sec = s.query(Secretaria).filter_by(sigla="IPS_T").one()
    docs = s.query(Documento).filter_by(secretaria_id=sec.id).all()
    check(sec.tipo == "envio" and len(docs) == 1 and docs[0].tamanho_bytes == 13, "um so registro, atualizado")
    caminho = docs[0].minio_path
check(storage.existe(storage.chave(caminho)) and storage.tamanho(storage.chave(caminho)) == 13, f"arquivo no disco ({caminho})")
check(envia("IPS_T", "../../fora.csv", b"x").json()["arquivo"] == "fora.csv", "nome com pasta nao sai do lugar")
check(envia("IPS_T", "virus.exe", b"x").status_code == 400, "recusa tipo nao aceito")
check(envia("a b", "x.csv", b"x").status_code == 400, "recusa sigla invalida")
check(envia("IPS_T", "x.csv", b"").status_code == 400, "recusa arquivo vazio")
check(envia("IPS_T", "x.csv", b"x", {"Content-Type": "text/plain"}).status_code == 415,
      "recusa o tipo que outro site conseguiria enviar sem permissao")
with SessionLocal() as s:
    s.add(Secretaria(sigla="PORTAL_T", url_base="https://x.gov.br", tipo="crawl"))
    s.commit()
check(envia("PORTAL_T", "x.csv", b"x").status_code == 409, "nao mistura com fonte de coleta propria")
check(c.post("/api/v1/jobs/start", json={"secretarias": ["IPS_T"]}).status_code == 400, "fonte de envio nao se coleta")
t = c.get("/api/v1/tarefas")
check(t.status_code in (200, 404), "lista de tarefas responde")
with SessionLocal() as s:
    sid = s.query(Secretaria).filter_by(sigla="IPS_T").one().id
check(c.delete(f"/api/v1/secretarias/{sid}").status_code == 200, "da para excluir a fonte")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
