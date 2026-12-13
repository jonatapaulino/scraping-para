"""O resumo do painel nao pode esperar a contagem dos arquivos no disco (que demora quando ha muito arquivo)."""
import threading
import time

from app import storage

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


def espera():
    for _ in range(200):
        if not storage._contagem["rodando"]:
            return
        time.sleep(0.01)


libera, chamadas = threading.Event(), []


def contagem_lenta():
    chamadas.append(1)
    libera.wait(5)
    return {"arquivos": 3 * len(chamadas), "bytes": 100, "livre_bytes": 1}


original = storage.resumo
storage.resumo = contagem_lenta

t = time.monotonic()
r = storage.resumo_imediato()
check(time.monotonic() - t < 1 and r["arquivos"] is None and r["bytes"] is None, f"1a consulta responde na hora, sem esperar a contagem ({r})")
storage.resumo_imediato()
storage.resumo_imediato()
time.sleep(0.05)
check(len(chamadas) == 1, f"so uma contagem por vez ({len(chamadas)})")
libera.set()
espera()
r = storage.resumo_imediato()
check(r["arquivos"] == 3 and r["bytes"] == 100, f"depois de contar, mostra o resultado ({r})")
check(len(chamadas) == 1, "dentro da validade nao conta de novo")

storage._contagem["em"] -= storage.VALIDADE_CONTAGEM + 1
libera.clear()
r = storage.resumo_imediato()
check(r["arquivos"] == 3, "contagem vencida: responde com o valor anterior enquanto refaz")
libera.set()
espera()
check(storage.resumo_imediato()["arquivos"] == 6 and len(chamadas) == 2, "...e depois mostra o novo")


def quebra():
    raise OSError("disco")


storage.resumo = quebra
storage._contagem["em"] -= storage.VALIDADE_CONTAGEM + 1
storage.resumo_imediato()
espera()
r = storage.resumo_imediato()
check(r["arquivos"] == 6 and not storage._contagem["rodando"], "erro na contagem: mantem o ultimo valor e nao trava")

storage.resumo = original
r = original()
check(set(r) == {"arquivos", "bytes", "livre_bytes"}, "a contagem real continua com o mesmo formato")

raise SystemExit(1 if falhas else 0)
