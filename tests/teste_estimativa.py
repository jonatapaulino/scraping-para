"""Estimativa de tamanho antes de enfileirar: DATASUS pelos arquivos na fonte, o resto pelo historico."""
from app import datasus, estimativa, guarda_disco, transparencia
from app.database import SessionLocal, init_db
from app.models import Documento, DownloadStatus, JobStatus, ScrapingJob, Secretaria
from app.schemas import FolhaStartRequest

falhas = 0
GB, MB = 1024 ** 3, 1024 ** 2


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


# --- DATASUS: soma dos .dbc na fonte x fator medido ---
datasus._arquivos = lambda slug: [
    {"dir": "/d", "nome": "DNPA2020.dbc", "uf": "PA", "ano": 2020, "mes": None},
    {"dir": "/d", "nome": "DNPA2021.dbc", "uf": "PA", "ano": 2021, "mes": None},
    {"dir": "/d", "nome": "DNSP2020.dbc", "uf": "SP", "ano": 2020, "mes": None},
]
datasus._tamanhos = lambda d: {"DNPA2020.dbc": 10 * MB, "DNPA2021.dbc": 20 * MB, "DNSP2020.dbc": 100 * MB}
fator = datasus.FATOR_CSV["datasus_sinasc"]
est = datasus.estimar_bytes("datasus_sinasc", [({"ano": 2020}, "PA"), ({"ano": 2021}, "PA")])
check(est == int(30 * MB * fator), f"soma dos arquivos do Para x fator medido ({fator}): {est // MB} MB")
est_br = datasus.estimar_bytes("datasus_sinasc", [({"ano": 2020}, "PA"), ({"ano": 2020}, "SP")])
check(est_br == int(110 * MB * fator), "mais um estado entra na conta")
check(datasus.estimar_bytes("datasus_sinasc", [({"ano": 1900}, "PA")]) == 0, "periodo sem arquivo na fonte: zero")
check(datasus._tamanhos is not None, "leitura de tamanhos ligada")

# listagem do FTP nos dois estilos (DOS e Unix)
class _Ftp:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def dir(self, d, cb):
        cb("12-31-24  10:00AM              1847356 DNPA2024.dbc")
        cb("-rw-r--r--   1 ftp ftp      2048 Dec 31 2024 DNPA2023.dbc")
        cb("linha-quebrada")


datasus._ftp = lambda: _Ftp()
datasus._tam_cache.clear()
import app.datasus as _d  # noqa: E402  (recarrega a funcao real, trocada acima)
import importlib  # noqa: E402

importlib.reload(_d)
_d._ftp = lambda: _Ftp()
tam = _d._tamanhos("/novo")
check(tam == {"DNPA2024.dbc": 1847356, "DNPA2023.dbc": 2048}, f"listagem DOS e Unix lidas: {tam}")

# --- demais dados: media das coletas anteriores ---
init_db()
transparencia.DATASETS["teste_est"] = transparencia.DatasetSpec(
    "teste_est", "snapshot", lambda: [], lambda a, m: [{"sigla": "A"}, {"sigla": "B"}, {"sigla": "C"}],
    lambda r, s: iter([]))
req = FolhaStartRequest(dataset="teste_est", ano_ini=2020, mes_ini=1, ano_fim=2020, mes_fim=12)
guarda_disco.LIMITE_PAUSA = 500 * GB
guarda_disco.livre_bytes = lambda: 900 * GB

with SessionLocal() as s:
    sem = estimativa.estimar(s, req)
check(sem["unidades"] == 3 and sem["bytes"] is None, f"sem historico: conta as partes e NAO inventa tamanho: {sem['unidades']} partes")

with SessionLocal() as s:
    sec = Secretaria(sigla="EST_T", url_base="https://x.pa.gov.br")
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.COMPLETED, tipo="teste_est")
    s.add(job)
    s.flush()
    for org, st, tam in (("A", DownloadStatus.SUCCESS, 100 * MB), ("B", DownloadStatus.SUCCESS, 300 * MB),
                         ("X", DownloadStatus.SEM_DADOS, None)):
        s.add(Documento(secretaria_id=sec.id, job_id=job.id, status_download=st, tamanho_bytes=tam,
                        url_origem=f"transparencia://teste_est/snapshot/{org}"))
    s.commit()
with SessionLocal() as s:
    com = estimativa.estimar(s, req)
# media 200 MB x 3 partes x 2/3 (uma de cada 3 partes veio vazia no historico) = 400 MB
check(com["bytes"] == 400 * MB and com["base"] == "média das coletas anteriores", f"com historico: media x partes x fracao com dados = {com['bytes'] // MB} MB")
check(com["cabe"] is True, "cabe: 900 GB livres - 400 MB continua acima do limite de 500 GB")

guarda_disco.livre_bytes = lambda: 500 * GB + 100 * MB
with SessionLocal() as s:
    apertado = estimativa.estimar(s, req)
check(apertado["cabe"] is False, "apertado: sobraria menos que o limite, a coleta pausaria")
check(estimativa.estimar(SessionLocal(), FolhaStartRequest(dataset="*", ano_ini=2020, mes_ini=1, ano_fim=2020, mes_fim=12))["unidades"] is None,
      "'todos os datasets' nao tem estimativa")

raise SystemExit(1 if falhas else 0)
