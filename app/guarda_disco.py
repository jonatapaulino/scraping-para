"""Guarda de disco: pausa as coletas quando o espaco livre fica abaixo de um limite.

Tres limites (GB livres), ajustaveis por variavel de ambiente:
- pausa  (500): nenhuma coleta nova comeca e as partes das coletas em andamento esperam
- retoma (550): volta sozinho quando o espaco passar disso (50 GB a mais, para nao ligar e desligar)
- critico (100): abaixo disso para ate a atualizacao automatica (diarios); protege o servidor

A atualizacao automatica (diarios) e pequena (poucos GB), entao so para no limite critico.
O estado ("pausado") fica num arquivo ao lado dos dados, para todos os processos verem o mesmo."""
import json
import logging
import os
import shutil
from datetime import datetime, timezone

from app import config

log = logging.getLogger(__name__)

GB = 1024 ** 3
LIMITE_PAUSA = float(os.getenv("DISCO_LIMITE_PAUSA_GB", "500")) * GB
LIMITE_RETOMA = float(os.getenv("DISCO_LIMITE_RETOMA_GB", "550")) * GB
LIMITE_CRITICO = float(os.getenv("DISCO_LIMITE_CRITICO_GB", "100")) * GB
CAMINHO = os.getenv("GUARDA_DISCO_ESTADO", os.path.join(config.ARQUIVOS_DIR, ".guarda", "estado.json"))


def livre_bytes() -> int | None:
    try:
        return shutil.disk_usage(config.ARQUIVOS_DIR).free
    except OSError:
        return None


def _le() -> dict:
    try:
        with open(CAMINHO, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"pausado": False, "desde": None}


def _grava(estado: dict) -> None:
    os.makedirs(os.path.dirname(CAMINHO), exist_ok=True)
    tmp = CAMINHO + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(estado, f)
    os.replace(tmp, CAMINHO)


def total_bytes() -> int | None:
    try:
        return shutil.disk_usage(config.ARQUIVOS_DIR).total
    except OSError:
        return None


def deve_pausar(livre: int | None, ja_pausado: bool, total: int | None = None) -> bool:
    """Com histerese: pausa abaixo de LIMITE_PAUSA e so volta acima de LIMITE_RETOMA.
    - Sem leitura do disco (livre=None): mantem o estado de antes (uma falha de leitura nao liga nem desliga a pausa).
    - Disco menor que o limite de retomada (maquina de desenvolvimento, volume pequeno): a pausa nunca poderia
      terminar; a guarda fica desligada em vez de travar tudo."""
    if livre is None:
        return ja_pausado
    if total is not None and total <= LIMITE_RETOMA:
        return False
    return livre < (LIMITE_RETOMA if ja_pausado else LIMITE_PAUSA)


def bloqueada(prioridade: bool = False, livre: int | None = None) -> bool:
    """True se uma coleta NAO deve comecar/continuar agora. prioridade = atualizacao automatica."""
    livre = livre_bytes() if livre is None else livre
    if livre is None:
        return False
    if prioridade:
        return livre < LIMITE_CRITICO
    return deve_pausar(livre, bool(_le().get("pausado")), total_bytes())


def avalia(livre: int | None = None) -> dict:
    """Atualiza o estado gravado e diz se mudou (pausou ou voltou) desde a ultima avaliacao."""
    livre = livre_bytes() if livre is None else livre
    antes = bool(_le().get("pausado"))
    agora = deve_pausar(livre, antes, total_bytes())
    mudou = agora != antes
    if mudou:
        _grava({"pausado": agora, "desde": datetime.now(timezone.utc).isoformat()})
        log.warning("Guarda de disco: coletas %s (livre: %.0f GB)", "PAUSADAS" if agora else "retomadas", (livre or 0) / GB)
    return {"livre": livre, "pausado": agora, "mudou": mudou}


def estado() -> dict:
    """Para o painel."""
    livre = livre_bytes()
    return {"pausada": deve_pausar(livre, bool(_le().get("pausado")), total_bytes()), "limite_pausa_gb": round(LIMITE_PAUSA / GB),
            "limite_retoma_gb": round(LIMITE_RETOMA / GB), "limite_critico_gb": round(LIMITE_CRITICO / GB)}


def texto_do_aviso(livre: int | None, pausado: bool) -> tuple[str, str]:
    gb = (livre or 0) / GB
    if pausado:
        return ("Coletas pausadas: pouco espaço em disco",
                f"Restam {gb:.0f} GB livres no servidor, abaixo do limite de {LIMITE_PAUSA / GB:.0f} GB.\n\n"
                "As coletas novas não começam e as partes em andamento esperam. As atualizações diárias seguem "
                f"até {LIMITE_CRITICO / GB:.0f} GB. Libere espaço para a coleta voltar sozinha "
                f"(volta acima de {LIMITE_RETOMA / GB:.0f} GB).")
    return ("Coletas retomadas",
            f"O espaço livre voltou a {gb:.0f} GB (acima de {LIMITE_RETOMA / GB:.0f} GB). As coletas continuam sozinhas.")
