"""Espelho de pastas (IBGE): leitura da listagem, regras por orgao e fechamento da coleta."""
from app import espelho, tasks, transparencia
from app.database import SessionLocal, init_db
from app.models import Documento, DownloadStatus, JobPending, JobStatus, ScrapingJob, Secretaria

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


# --- listagem HTML (Apache) ---
class _Resp:
    def __init__(self, texto):
        self.content = texto.encode("latin-1")

    def raise_for_status(self):
        pass


PAGINA = """<table>
<tr><td><a href="/Censos/">Parent Directory</a> </td><td>&nbsp;</td><td align="right"> - </td></tr>
<tr><td><a href="csv/">csv/</a> </td><td align="right">2026-09-14 14:41 </td><td align="right"> - </td></tr>
<tr><td><a href="15_PA.zip">15_PA.zip</a></td><td align="right">2026-09-14 14:41  </td><td align="right"> 37M </td></tr>
<tr><td><a href="Todas_as_UFs.zip">Todas_as_UFs.zip</a></td><td align="right">2026-09-14 14:41  </td><td align="right">1.0G </td></tr>
<tr><td><a href="LEIA%20ME%20%c3%a7.pdf">LEIA ME</a></td><td align="right">2026-09-14 14:41  </td><td align="right">120K </td></tr>
</table>"""


class _Cliente:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url):
        return _Resp(PAGINA)


espelho.http_client.new_client = lambda *a, **kw: _Cliente()
itens = espelho.listar("https://x/")
check([i[0] for i in itens] == ["csv/", "15_PA.zip", "Todas_as_UFs.zip", "LEIA%20ME%20%c3%a7.pdf"],
      f"listagem: pasta-mae ignorada, nomes percent-encoded: {[i[0] for i in itens]}")
check([i[1] for i in itens] == [True, False, False, False], "distingue pasta de arquivo")
check(itens[2][2] == 1024 ** 3 and itens[1][2] == 37 * 1024 ** 2, "tamanhos lidos (M e G)")
check(espelho._nome_seguro("Áreas de Ponderação.xlsx") == "Areas_de_Ponderacao.xlsx", "nome sem acento nem espaco")

# --- regras: so os arquivos que combinam, sem descer em pastas se nao pedido ---
arqs = list(espelho.varrer("https://x/", espelho.regra("d/", rx=r"^15_PA\.zip$", sub="csv")))
check([(a["sub"], a["nome"]) for a in arqs] == [("csv", "15_PA.zip")], f"filtro por nome e pasta de destino: {arqs}")
check(arqs[0]["url"] == "https://x/d/15_PA.zip", "url completa do arquivo")

# --- orgaos: sem escolher = so os padrao (o Brasil inteiro nao entra sozinho) ---
espelho.varrer = lambda base, r, *a, **k: iter([{"url": "u/" + r["dir"], "sub": r["sub"], "nome": "a.zip"}])
sem = {a["orgao"] for a in espelho.arquivos("ibge_censo2022", {}, None)}
check(sem == {"PA", "DOC"}, f"'todos os orgaos' = Para e documentacao, sem o Brasil inteiro: {sorted(sem)}")
br = {a["orgao"] for a in espelho.arquivos("ibge_censo2022", {}, ["br"])}
check(br == {"BR"}, "BR so entra se escolhido")
check(list(espelho.arquivos("ibge_censo2022", {}, ["XX"])) == [], "orgao desconhecido nao baixa nada")
pn = list(espelho.arquivos("ibge_pnadc", {"ano": 2019}, None))
check(pn and pn[0]["sub"] == "2019" and pn[0]["orgao"] == "BR", "PNAD: uma pasta por ano")

# --- registro no sistema ---
for slug in ("ibge_censo2022", "ibge_censo2010", "ibge_pnadc", "ibge_pnadc_doc"):
    sp = transparencia.DATASETS.get(slug)
    check(sp is not None and sp.bruto and not sp.incluir_em_todos and sp.iter_docs is not None,
          f"{slug} registrado como espelho e fora de 'todos os datasets'")

# --- "todos os orgaos" = so os padrao (o DATASUS nao vira o Brasil inteiro sem querer) ---
lista = lambda ano, mes: [{"sigla": "PA"}, {"sigla": "BR"}, {"sigla": "SP"}]
sem_padrao = transparencia.DatasetSpec("x", "ano", lambda: [], lista, lambda r, s: iter(()))
com_padrao = transparencia.DatasetSpec("x", "ano", lambda: [], lista, lambda r, s: iter(()), orgaos_padrao=("PA",))
check([g["sigla"] for g in tasks.orgaos_do_recorte(sem_padrao, 2020, 0)] == ["PA", "BR", "SP"], "sem padrao definido: todos da lista (comportamento antigo)")
check([g["sigla"] for g in tasks.orgaos_do_recorte(com_padrao, 2020, 0)] == ["PA"], "com padrao (PA): so o Para")
check(transparencia.DATASETS["datasus_sih"].orgaos_padrao == ("PA",), "DATASUS: padrao = so o Para")
check(set(transparencia.DATASETS["ibge_censo2022"].orgaos_padrao) == {"PA", "DOC"}, "IBGE Censo 2022: padrao = Para e documentacao (sem o Brasil)")

# --- INEP: lista de arquivos pela pagina do gov.br e certificado intermediario so para o host do INEP ---
import ssl
from app import http_client

PAGINA_INEP = """<a href="https://download.inep.gov.br/dados_abertos/microdados_censo_escolar_2023.zip">2023</a>
<a href="https://download.inep.gov.br/dados_abertos/microdados_censo_escolar_2022.zip">2022</a>
<a href="https://download.inep.gov.br/microdados/RIPD_dos_microdados_do_Enem.pdf">RIPD</a>
<a href="https://outro.site/arquivo_2023.zip">de fora</a>"""


class _ClienteInep(_Cliente):
    def get(self, url):
        r = _Resp(PAGINA_INEP)
        r.text = PAGINA_INEP
        return r


espelho.http_client.new_client = lambda *a, **kw: _ClienteInep()
espelho._inep_cache.clear()
check([p["ano"] for p in espelho.periodos("inep_censo_escolar")] == [2022, 2023], "INEP: um periodo por ano achado na pagina")
arq = list(espelho.arquivos("inep_censo_escolar", {"ano": 2023}, None))
check(len(arq) == 1 and arq[0]["nome"] == "microdados_censo_escolar_2023.zip" and arq[0]["sub"] == "2023" and arq[0]["orgao"] == "BR",
      f"INEP: so os arquivos do ano pedido, em BR/<ano>: {arq}")
check(arq[0]["url"].startswith("https://"), "INEP: o download e por HTTPS (nada de http)")
doc = list(espelho.arquivos("inep_documentos", {}, None))
check([d["nome"] for d in doc] == ["RIPD_dos_microdados_do_Enem.pdf"], "INEP: arquivos sem ano vao para os documentos, e link de outro site e ignorado")

PAGINA_INEP = """<a href="https://download.inep.gov.br/microdados/2005_a_2015/microdados_enem_por_escola.zip">x</a>
<a href="https://download.inep.gov.br/microdados/2019/nota_tecnica.pdf">nota</a>"""
espelho._inep_cache.clear()
check([p["ano"] for p in espelho.periodos("inep_outros")] == [2005], "INEP: sem ano no nome, o arquivo compactado usa o ano da pasta")
check([d["nome"] for d in espelho.arquivos("inep_documentos", {}, None)] == ["nota_tecnica.pdf"],
      "INEP: documento sem ano no nome continua nos documentos, mesmo em pasta com ano")

ctx = http_client.verify_para("https://download.inep.gov.br/dados_abertos/x.zip")
check(isinstance(ctx, ssl.SSLContext) and ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname,
      "INEP: contexto proprio, com a verificacao do certificado e do nome do site LIGADA")
check(http_client.verify_para("https://www.ibge.gov.br/x") is True, "outros sites: verificacao padrao, sem contexto especial")
nomes_na_loja = {dict(t[0] for t in c["subject"]).get("commonName") for c in ctx.get_ca_certs()}
check("RNP ICPEdu GR46 OV TLS CA 2025" in nomes_na_loja, "INEP: o certificado intermediario esta na loja de confianca do contexto")

# --- fechamento: SUCCESS, SEM_DADOS e FAILED com motivo ---
init_db()
with SessionLocal() as s:
    sec = Secretaria(sigla="ESPELHO_T", url_base="https://x.pa.gov.br")
    s.add(sec)
    s.flush()
    job = ScrapingJob(secretaria_id=sec.id, status=JobStatus.RUNNING, tipo="ibge_censo2022")
    s.add(job)
    s.flush()
    s.add(JobPending(job_id=job.id, pending=3))
    ids = []
    for i in range(3):
        d = Documento(secretaria_id=sec.id, job_id=job.id, status_download=DownloadStatus.PENDING,
                      url_origem=f"transparencia://ibge_censo2022/snapshot/T{i}")
        s.add(d)
        s.flush()
        ids.append(d.id)
    s.commit()
    job_id = job.id

spec = transparencia.DATASETS["ibge_censo2022"]
tasks.time.sleep = lambda *_: None
arquivos = [{"url": "u1", "orgao": "PA", "sub": "csv", "nome": "a.zip"}, {"url": "u2", "orgao": "PA", "sub": "csv", "nome": "b.zip"}]


def roda(documento_id, docs, baixa):
    object.__setattr__(spec, "iter_docs", lambda recorte, siglas: iter(docs))
    tasks._baixa_arquivo_bruto = baixa
    tasks._fetch_bruto("ibge_censo2022", spec, job_id, documento_id, {}, ["PA"])
    with SessionLocal() as s:
        return s.get(Documento, documento_id)


ok = roda(ids[0], arquivos, lambda ds, d: (100, d["nome"] == "a.zip"))
check(ok.status_download == DownloadStatus.SUCCESS and ok.tamanho_bytes == 200 and ok.notificado_em is not None,
      "tudo certo (1 baixado, 1 que ja estava): SUCCESS, tamanho somado, fora do e-mail de avisos")
# acima de 2 GB (Censo 2022 do Brasil): antes estourava a coluna INTEGER
with SessionLocal() as s:
    grande_id = s.get(Documento, ids[0]).id
    s.get(Documento, grande_id).tamanho_bytes = 4_200_000_000
    s.commit()
with SessionLocal() as s:
    check(s.get(Documento, grande_id).tamanho_bytes == 4_200_000_000, "tamanho acima de 2 GB e gravado (coluna BIGINT)")
vazio = roda(ids[1], [], lambda ds, d: (0, False))
check(vazio.status_download == DownloadStatus.SEM_DADOS, "nenhum arquivo no recorte: SEM_DADOS (nao e erro)")


def quebra(ds, d):
    if d["nome"] == "b.zip":
        raise ValueError("o site devolveu uma pagina em vez do arquivo")
    return 100, True


ruim = roda(ids[2], arquivos, quebra)
check(ruim.status_download == DownloadStatus.FAILED and "1 arquivo(s)" in (ruim.erro or "") and "b.zip" in ruim.erro,
      f"um arquivo falhou: FAILED com o motivo: {ruim.erro}")
with SessionLocal() as s:
    j = s.get(ScrapingJob, job_id)
check(j.status == JobStatus.COMPLETED, "ao fechar as 3 unidades o job conclui")

raise SystemExit(1 if falhas else 0)
