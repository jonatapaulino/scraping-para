"""Perfil por site: certificado, proxy, cabecalhos e ritmo vem de uma tabela, nao do codigo."""
import json
import os
import ssl
import tempfile

from app import http_client as h

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


h.PERFIS_ARQUIVO = os.path.join(tempfile.mkdtemp(), "sites.json")

# --- perfil embutido (INEP) continua valendo sem arquivo nenhum ---
ctx = h.verify_para("https://download.inep.gov.br/x.zip")
check(isinstance(ctx, ssl.SSLContext) and ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED,
      "INEP: certificado completado, verificacao do HTTPS e do nome do site ligadas")
check(h.verify_para("https://www.ibge.gov.br/x") is True, "site sem perfil: verificacao padrao")
check(h.perfil_para("https://www.ibge.gov.br/x") == {}, "site sem perfil: perfil vazio")

# --- arquivo acrescenta perfis sem lancar versao ---
with open(h.PERFIS_ARQUIVO, "w", encoding="utf-8") as f:
    json.dump({"site-fragil.gov.br": {"ritmo_s": 2, "cabecalhos": {"Referer": "https://site-fragil.gov.br/"}},
               "Outro.GOV.br": {"proxy": "http://proxy.local:3128"}, "lixo": "nao e um perfil"}, f)
check(h.perfil_para("https://site-fragil.gov.br/a")["ritmo_s"] == 2, "perfil do arquivo e lido")
check(h.perfil_para("https://outro.gov.br/a").get("proxy") == "http://proxy.local:3128", "nome do site sem diferenciar maiusculas")
check("lixo" not in h.perfis(), "entrada que nao e perfil e ignorada")
check("download.inep.gov.br" in h.perfis(), "o arquivo nao apaga os perfis embutidos")

c = h.new_client("https://site-fragil.gov.br/a")
check(c.headers.get("Referer") == "https://site-fragil.gov.br/" and "Mozilla" in c.headers.get("User-Agent", ""),
      "cliente do site leva os cabecalhos do perfil e mantem o navegador")
c.close()
c = h.new_client("https://www.ibge.gov.br/a", headers={"X-Teste": "1"})
check(c.headers.get("X-Teste") == "1", "cabecalho passado na chamada tambem vale")
c.close()

# --- arquivo invalido e ignorado, nao derruba ---
with open(h.PERFIS_ARQUIVO, "w", encoding="utf-8") as f:
    f.write("{isso nao e json")
os.utime(h.PERFIS_ARQUIVO, (os.path.getatime(h.PERFIS_ARQUIVO), os.path.getmtime(h.PERFIS_ARQUIVO) + 5))
check(h.perfil_para("https://site-fragil.gov.br/a") == {} and "download.inep.gov.br" in h.perfis(),
      "arquivo quebrado: ignorado, perfis embutidos seguem")

# --- ritmo: espera so quando acessa o mesmo site rapido demais ---
with open(h.PERFIS_ARQUIVO, "w", encoding="utf-8") as f:
    json.dump({"lento.gov.br": {"ritmo_s": 3}}, f)
os.utime(h.PERFIS_ARQUIVO, (os.path.getatime(h.PERFIS_ARQUIVO), os.path.getmtime(h.PERFIS_ARQUIVO) + 10))
esperas, relogio = [], [100.0]
h.time.sleep = lambda s: (esperas.append(round(s, 2)), relogio.__setitem__(0, relogio[0] + s))
h.time.monotonic = lambda: relogio[0]
h._ultimo_acesso.clear()
h.respeitar_ritmo("https://lento.gov.br/1")
check(esperas == [], "primeiro acesso: nao espera")
relogio[0] += 1.0
h.respeitar_ritmo("https://lento.gov.br/2")
check(esperas == [2.0], f"segundo acesso 1 s depois: espera os 2 s que faltam ({esperas})")
relogio[0] += 10.0
h.respeitar_ritmo("https://lento.gov.br/3")
check(esperas == [2.0], "acesso depois de muito tempo: nao espera")
h.respeitar_ritmo("https://outro-site.gov.br/1")
check(esperas == [2.0], "site sem perfil: nunca espera")

raise SystemExit(1 if falhas else 0)
