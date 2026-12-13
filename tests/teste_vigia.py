"""Vigia: falhas novas, fila parada, aviso por e-mail e saude das fontes (banco real, sem rede)."""
import uuid
from datetime import datetime, timedelta, timezone

from app import espelho, notificacoes, routers, transparencia, vigia
from app.database import SessionLocal, init_db
from app.models import (
    ColetaFila,
    Documento,
    DownloadStatus,
    FonteSaude,
    JobStatus,
    Ocorrencia,
    ScrapingJob,
    Secretaria,
)

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


init_db()
agora = datetime.now(timezone.utc)
sufixo = uuid.uuid4().hex[:6].upper()

with SessionLocal() as s:
    sec = Secretaria(sigla=f"V{sufixo}", url_base="https://x.pa.gov.br")
    s.add(sec)
    s.commit()
    sec_id = sec.id


def novo_job(**kw):
    with SessionLocal() as s:
        j = ScrapingJob(secretaria_id=sec_id, status=JobStatus.RUNNING, tipo="teste_vigia", **kw)
        s.add(j)
        s.commit()
        return j.id


def novo_doc(job_id, status, url=None, erro=None, **kw):
    with SessionLocal() as s:
        d = Documento(secretaria_id=sec_id, job_id=job_id, status_download=status, erro=erro,
                      url_origem=url or f"transparencia://folha/2026/01/{uuid.uuid4().hex[:8]}", **kw)
        s.add(d)
        s.commit()
        return d.id


# ------------------------------------------------------------------ falhas novas
job = novo_job()
with SessionLocal() as s:
    check(vigia.conferir_falhas(s, agora) == "primeira conferencia", "primeira conferencia so memoriza (nao avisa do que ja falhava)")
    check(vigia.conferir_falhas(s, agora) == "sem falhas novas", "sem falha nova: nada a avisar")
for _ in range(3):
    novo_doc(job, DownloadStatus.FAILED, erro="Falhou: timeout no portal")
novo_doc(job, DownloadStatus.FAILED, url="transparencia://empenhos/2026/02/X", erro="HTTP 500")
with SessionLocal() as s:
    r = vigia.conferir_falhas(s, agora)
    o = s.query(Ocorrencia).filter_by(tipo="falha").one()
check(r == "4 falha(s) nova(s)", f"quatro falhas novas viram uma ocorrencia ({r})")
check("folha: 3 nova(s)" in o.detalhe and "empenhos: 1 nova(s)" in o.detalhe, "agrupa por fonte e motivo, com a contagem")
novo_doc(job, DownloadStatus.FAILED, erro="Falhou: timeout no portal")
with SessionLocal() as s:
    r = vigia.conferir_falhas(s, agora + timedelta(minutes=10))
check(r == "aguardando o intervalo entre avisos", "outra falha dentro de 1 hora: espera, sem encher a caixa de e-mail")
with SessionLocal() as s:
    r = vigia.conferir_falhas(s, agora + timedelta(hours=2))
    n = s.query(Ocorrencia).filter_by(tipo="falha").count()
check(r == "1 falha(s) nova(s)" and n == 2, f"passada 1 hora, a falha que ficou esperando e avisada ({r})")
with SessionLocal() as s:
    s.query(Documento).filter(Documento.job_id == job).delete()
    s.commit()
    vigia.conferir_falhas(s, agora + timedelta(hours=3))
novo_doc(job, DownloadStatus.FAILED, erro="Falhou: timeout no portal")
with SessionLocal() as s:
    r = vigia.conferir_falhas(s, agora + timedelta(hours=5))
check(r == "1 falha(s) nova(s)", "falhas refeitas/descartadas baixam a contagem: a proxima que aparecer volta a ser novidade")

# ------------------------------------------------------------------ fila parada
velho = agora - timedelta(hours=6)
recente = agora - timedelta(minutes=20)


def novo_item(status, job_id=None, criada=None, prioridade=False, iniciada=None):
    with SessionLocal() as s:
        i = ColetaFila(dataset="folha", ano_ini=2026, mes_ini=1, ano_fim=2026, mes_fim=1, status=status,
                       job_id=job_id, prioridade=prioridade, iniciada_em=iniciada,
                       criada_em=criada or agora)
        s.add(i)
        s.commit()
        return i.id


with SessionLocal() as s:  # limpa o que sobrou das etapas acima
    s.query(ColetaFila).delete()
    s.commit()

j_parado = novo_job(started_at=velho)
novo_doc(j_parado, DownloadStatus.SUCCESS, downloaded_at=velho, created_at=velho)
i_parado = novo_item("RODANDO", j_parado, iniciada=velho)
j_vivo = novo_job()
novo_doc(j_vivo, DownloadStatus.SUCCESS, downloaded_at=recente, created_at=velho)
novo_item("RODANDO", j_vivo, iniciada=velho, prioridade=True)
j_espera = novo_job(started_at=velho)
novo_doc(j_espera, DownloadStatus.SUCCESS, downloaded_at=velho, created_at=velho)
novo_doc(j_espera, DownloadStatus.PENDING, created_at=velho, proxima_tentativa=agora + timedelta(minutes=30))
novo_item("RODANDO", j_espera, iniciada=velho, prioridade=None)
with SessionLocal() as s:
    achados = vigia.conferir_fila_parada(s, agora)
check(len(achados) == 1 and f"item {i_parado}" in achados[0], f"so a coleta sem progresso ha 6 horas e dada como parada ({achados})")
with SessionLocal() as s:
    check(vigia.conferir_fila_parada(s, agora) == [], "o mesmo item nao e avisado duas vezes")

with SessionLocal() as s:
    s.query(ColetaFila).delete()
    s.commit()
i_espera = novo_item("AGUARDANDO", criada=agora - timedelta(hours=1))
novo_item("AGUARDANDO", criada=agora - timedelta(minutes=5), prioridade=True)
with SessionLocal() as s:
    achados = vigia.conferir_fila_parada(s, agora)
check(len(achados) == 1 and f"item {i_espera}" in achados[0], f"item esperando ha mais de 30 min e ninguem rodando: avisa ({achados})")
novo_item("RODANDO", novo_job(), criada=agora - timedelta(hours=2), iniciada=agora)
with SessionLocal() as s:
    s.query(Ocorrencia).filter_by(tipo="fila_parada").delete()
    s.commit()
    achados = vigia.conferir_fila_parada(s, agora)
check(achados == [], "com algo rodando na faixa dele, o item que espera e fila normal (nao avisa)")

# ------------------------------------------------------------------ e-mail unico com tudo o que ficou pendente
enviados = []
cfg_sem = {**notificacoes.PADRAO}
cfg_com = {**notificacoes.PADRAO, "destinatarios": ["a@x.com"], "smtp_host": "smtp.x.com", "url_painel": "http://painel"}
notificacoes.enviar = lambda cfg, assunto, texto, html=None: enviados.append((assunto, texto))
with SessionLocal() as s:
    s.query(Ocorrencia).delete()
    s.commit()
    vigia.registrar(s, "fonte", "Fonte A parou", "motivo a")
    vigia.registrar(s, "falha", "3 falhas novas", "motivo b")
    notificacoes.carregar = lambda: cfg_sem
    check(vigia.enviar_pendentes(s) == "sem e-mail configurado" and not enviados, "sem e-mail configurado nao envia")
    check(s.query(Ocorrencia).filter_by(avisada=True).count() == 0, "...e nao marca como avisada (saem quando configurar)")
    notificacoes.carregar = lambda: cfg_com
    r = vigia.enviar_pendentes(s)
    check(r == "avisou 2" and len(enviados) == 1, f"duas ocorrencias saem em UM e-mail ({r})")
    check("Fonte A parou" in enviados[0][1] and "3 falhas novas" in enviados[0][1] and "http://painel/ui#saude" in enviados[0][1],
          "o e-mail traz as duas e o endereco da tela")
    check(vigia.enviar_pendentes(s) == "nada a avisar", "o que ja foi avisado nao sai de novo")
    velha = Ocorrencia(tipo="falha", titulo="muito antiga", quando=agora - timedelta(days=3))
    s.add(velha)
    s.commit()
    check(vigia.enviar_pendentes(s) == "nada a avisar", "ocorrencia com mais de 24 h nao vira e-mail de surpresa")

    def quebrado(*a, **k):
        raise OSError("sem rede")
    notificacoes.enviar = quebrado
    vigia.registrar(s, "fonte", "Fonte B parou")
    check(vigia.enviar_pendentes(s) == "falhou", "e-mail que falha nao some: fica para a proxima conferencia")
    check(s.query(Ocorrencia).filter_by(titulo="Fonte B parou", avisada=False).count() == 1, "...e continua nao avisada")

# ------------------------------------------------------------------ saude das fontes
with SessionLocal() as s:
    s.query(Ocorrencia).delete()
    s.query(FonteSaude).delete()
    s.commit()
    vigia.guardar_teste(s, "folha", "Folha", True, "ok", agora)
    check(s.query(Ocorrencia).count() == 0, "fonte nova que funciona: sem ocorrencia")
    vigia.guardar_teste(s, "folha", "Folha", False, "HTTP 500", agora + timedelta(days=7))
    o = s.query(Ocorrencia).one()
    check("parou de funcionar" in o.titulo and o.chave == "folha", "funcionava e parou: ocorrencia")
    vigia.guardar_teste(s, "folha", "Folha", False, "HTTP 502", agora + timedelta(days=14))
    check(s.query(Ocorrencia).count() == 1, "continua quebrada: nao repete a ocorrencia")
    check(s.get(FonteSaude, "folha").detalhe == "HTTP 502", "...mas o detalhe do ultimo teste e atualizado")
    check(abs((s.get(FonteSaude, "folha").desde - (agora + timedelta(days=7))).total_seconds()) < 1, "...e 'desde' continua sendo quando quebrou")
    vigia.guardar_teste(s, "folha", "Folha", True, "ok", agora + timedelta(days=21))
    check(s.query(Ocorrencia).filter(Ocorrencia.titulo.like("%voltou%")).count() == 1, "voltou a funcionar: ocorrencia")
    vigia.guardar_teste(s, "novo", "Novo", False, "404", agora)
    check(s.query(Ocorrencia).filter(Ocorrencia.titulo.like("%problema: Novo")).count() == 1, "fonte que ja aparece quebrada na primeira vez: ocorrencia")


def spec(**kw):
    base = dict(slug="x", granularity="mes", list_periods=lambda: [{"ano": 2025, "mes": 1}, {"ano": 2026, "mes": 3}],
                list_orgaos=lambda a, m: [{"sigla": "A", "orgao": "A"}], iter_rows=lambda r, s: iter(()))
    base.update(kw)
    return transparencia.DatasetSpec(**base)


transparencia.DATASETS["x_ok"] = spec()
ok, det = vigia.testar_dataset("x_ok")
check(ok and "2026" in det, f"dado que responde: ok ({det})")


def explode():
    raise RuntimeError("conexao recusada")


transparencia.DATASETS["x_explode"] = spec(list_periods=explode)
ok, det = vigia.testar_dataset("x_explode")
check(not ok and "conexao recusada" in det, f"site fora do ar: problema com o motivo ({det})")
transparencia.DATASETS["x_vazio"] = spec(list_periods=lambda: [])
ok, det = vigia.testar_dataset("x_vazio")
check(not ok and "vazia" in det, f"lista de periodos vazia: problema ({det})")
transparencia.DATASETS["x_snap"] = spec(granularity="snapshot", list_periods=lambda: [])
check(vigia.testar_dataset("x_snap")[0], "dado de uma foto so (sem periodos) nao e problema")
transparencia.DATASETS["x_semorgao"] = spec(list_orgaos=lambda a, m: [])
check(not vigia.testar_dataset("x_semorgao")[0], "nenhum dos periodos recentes tem orgao: problema")
transparencia.DATASETS["x_mes_corrente"] = spec(
    list_periods=lambda: [{"ano": 2026, "mes": 10}, {"ano": 2026, "mes": 11}, {"ano": 2026, "mes": 12}],
    list_orgaos=lambda a, m: [] if m == 12 else [{"sigla": "A", "orgao": "A"}])
ok, det = vigia.testar_dataset("x_mes_corrente")
check(ok, f"mes corrente ainda sem orgaos (dezembro) mas os anteriores tem: nao e problema ({det})")
check(not vigia.testar_dataset("nao_existe")[0], "dado que nao existe mais: problema")

# espelho com links vindos de pagina: um link com 404 e pego (o caso do TALIS 2018)
espelho.FONTES["x_inep"] = {"paginas": ["x"], "gran": "ano", "orgaos": {"BR": ("Brasil", True, None)}}
arquivos = [{"url": "https://d.gov/a.zip", "nome": "a.zip", "orgao": "BR", "sub": "2017"},
            {"url": "https://d.gov/talis.zip", "nome": "microdados_talis_2018.zip", "orgao": "BR", "sub": "2018"}]
transparencia.DATASETS["x_inep"] = spec(slug="x_inep", granularity="ano", bruto=True,
                                        list_periods=lambda: [{"ano": 2018, "mes": None}],
                                        iter_docs=lambda r, s: iter(arquivos))
vigia._head = lambda url: "HTTP 404" if "talis" in url else None
ok, det = vigia.testar_dataset("x_inep")
check(not ok and "talis_2018" in det and "HTTP 404" in det and "1 de 2" in det, f"link quebrado numa pagina do INEP: avisa qual ({det})")
vigia._head = lambda url: None
ok, det = vigia.testar_dataset("x_inep")
check(ok and "2 link(s)" in det, f"todos os links respondem: ok ({det})")


class _Resp:
    def __init__(self, code):
        self.status_code = code

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Cliente(_Resp):
    codigo = 200

    def stream(self, metodo, url):
        if self.codigo == 0:
            raise OSError("sem rota")
        return _Resp(self.codigo)


vigia.http_client.new_client = lambda *a, **k: _Cliente(0)
_Cliente.codigo = 200
check(vigia.testar_portal("https://p.gov.br")[0], "portal que responde 200: ok")
_Cliente.codigo = 503
ok, det = vigia.testar_portal("https://p.gov.br")
check(not ok and "503" in det, f"portal com erro 503: problema ({det})")
_Cliente.codigo = 0
ok, det = vigia.testar_portal("https://p.gov.br")
check(not ok and "sem rota" in det, f"portal sem resposta: problema com o motivo ({det})")
check(vigia.testar_portal("ftp://p.gov.br")[0], "endereco que nao e web: nao inventa problema")

with SessionLocal() as s:
    chaves = {c for c, _ in vigia.chaves_para_testar(s)}
check("folha" in chaves and f"portal:V{sufixo}" in chaves, "o teste cobre os dados abertos e os portais ativos")

# ------------------------------------------------------------------ o que o painel recebe
with SessionLocal() as s:
    d = routers.saude(s)
check(d["fontes"] and d["ocorrencias"] and "email_configurado" in d, "a tela Saude recebe fontes, ocorrencias e se ha e-mail")
check(d["com_problema"] == sum(1 for f in d["fontes"] if not f["ok"]), "contagem de fontes com problema bate com a lista")
check(d["fontes"][0]["ok"] is False, "as com problema vem primeiro")

j_erros = novo_job()
for _ in range(3):
    novo_doc(j_erros, DownloadStatus.FAILED, erro="Falhou: timeout no portal")
novo_doc(j_erros, DownloadStatus.FAILED, erro="HTTP 500")
with SessionLocal() as s:
    t = next(x for x in routers.progresso_tarefas(s)["tarefas"] if x["job_id"] == str(j_erros))
check(t.get("erros") and t["erros"][0] == {"motivo": "Falhou: timeout no portal", "partes": 3} and len(t["erros"]) == 2,
      f"cada tarefa mostra seus erros mais comuns: {t.get('erros')}")

raise SystemExit(1 if falhas else 0)
