"""Coleta paginada que cai no meio continua de onde parou. Sem banco e sem internet."""
import os
import tempfile

os.environ["ARQUIVOS_DIR"] = tempfile.mkdtemp()

from app import coleta, storage  # noqa: E402

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


pedidas, cai = [], {3}


def pagina(cfg, url):
    n = int(url.rsplit("=", 1)[1])
    pedidas.append(n)
    if n in cai:
        raise RuntimeError("site caiu")
    return [{"n": n}] if n <= 4 else []


coleta._pagina = coleta._pagina_insistindo = pagina
cfg = coleta.ColetaConfig(url="https://x.gov.br/a?p={page}", modo="json", max_paginas=10)
try:
    list(coleta.buscar_linhas(cfg, retomar=True))
    check(False, "a primeira tentativa cai")
except RuntimeError:
    check(pedidas == [1, 2, 3], f"a primeira tentativa cai na pagina 3 ({pedidas})")
pedidas.clear()
cai.clear()
linhas = list(coleta.buscar_linhas(cfg, retomar=True))
check([x["n"] for x in linhas] == [1, 2, 3, 4], f"todas as linhas, na ordem ({linhas})")
check(pedidas == [3, 4, 5], f"sem buscar de novo o que ja tinha ({pedidas})")
check(not any((storage.raiz() / ".paginas").iterdir()), "apaga as paginas quando termina")
pedidas.clear()
list(coleta.buscar_linhas(cfg))
check(pedidas == [1, 2, 3, 4, 5], "sem pedir retomada, busca tudo")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
