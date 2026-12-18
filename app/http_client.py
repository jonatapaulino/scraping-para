import json
import logging
import os
import random
import re
import ssl
import threading
import time

import httpx

from app import config, rede, tls

log = logging.getLogger(__name__)

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0",
]

JS_APP_MARKERS = ('id="app"', 'id="root"', "__NEXT_DATA__", "ng-app", "data-reactroot")


class RespostaGrande(ValueError):
    """A pagina/resposta passou de RESPOSTA_MAX_BYTES (nao adianta repetir)."""


def _proxy() -> str | None:
    return random.choice(config.PROXY_POOL) if config.PROXY_POOL else None


# ---- Perfil por site -------------------------------------------------------------------------
# Regras de UM site ficam numa tabela (host -> perfil), nao espalhadas pelo codigo. Chaves do perfil:
#   cadeia      certificado intermediario (.pem; nome dentro de app/certs ou caminho) para sites que servem
#               o certificado sem o intermediario. O HTTPS e o nome do site continuam verificados.
#   proxy       endereco de proxy so para este site
#   cabecalhos  cabecalhos extras (ex.: {"Referer": "..."})
#   ritmo_s     segundos minimos entre requisicoes a este site (educacao com servidores frageis)
# Os perfis embutidos abaixo valem sempre; o arquivo PERFIS_SITES (um JSON {host: perfil}) pode acrescentar
# ou trocar perfis SEM lancar versao nova. Um arquivo invalido e ignorado (o sistema segue com o padrao).
_CERTS = os.path.join(os.path.dirname(__file__), "certs")
PERFIS_PADRAO = {"download.inep.gov.br": {"cadeia": "rnp_icpedu_gr46_ov_tls_ca_2025.pem"},
                 "geoserver.funai.gov.br": {"cadeia": "sectigo_ov_r36.pem"}}
PERFIS_ARQUIVO = os.getenv("PERFIS_SITES", os.path.join(config.ARQUIVOS_DIR, ".perfis", "sites.json"))
_perfis_cache: dict = {"mtime": None, "dados": {}}
_ctx_cache: dict = {}
_ultimo_acesso: dict = {}
_trava_ritmo = threading.Lock()


def _valida_perfil(host: str, p: dict) -> dict:
    """So deixa passar chaves com o tipo certo; uma entrada ruim (ex.: "ritmo_s": "5s") e descartada
    com aviso, em vez de derrubar toda requisicao ao site."""
    ok = {}
    for chave in ("cadeia", "proxy"):
        if isinstance(p.get(chave), str) and p[chave].strip():
            ok[chave] = p[chave].strip()
        elif chave in p:
            log.warning("Perfil de %s: '%s' invalido, ignorado", host, chave)
    if isinstance(p.get("cabecalhos"), dict):
        ok["cabecalhos"] = {str(k): str(v) for k, v in p["cabecalhos"].items()}
    elif "cabecalhos" in p:
        log.warning("Perfil de %s: 'cabecalhos' invalido, ignorado", host)
    if "ritmo_s" in p:
        try:
            ritmo = float(p["ritmo_s"])
            if ritmo > 0:
                ok["ritmo_s"] = ritmo
        except (TypeError, ValueError):
            log.warning("Perfil de %s: 'ritmo_s' invalido, ignorado", host)
    return ok


def perfis() -> dict:
    """Perfis embutidos + os do arquivo (relido quando o arquivo muda)."""
    try:
        mtime = os.path.getmtime(PERFIS_ARQUIVO)
    except OSError:
        mtime = None
    if _perfis_cache["mtime"] != mtime or mtime is None and _perfis_cache["dados"]:
        extra = {}
        if mtime is not None:
            try:
                with open(PERFIS_ARQUIVO, encoding="utf-8") as f:
                    bruto = json.load(f)
                extra = {str(h).lower(): _valida_perfil(str(h), p) for h, p in bruto.items() if isinstance(p, dict)}
            except (OSError, ValueError, AttributeError):
                log.warning("Arquivo de perfis de sites invalido (%s): ignorado", PERFIS_ARQUIVO)
        _perfis_cache.update(mtime=mtime, dados=extra)
    return {**PERFIS_PADRAO, **_perfis_cache["dados"]}


def perfil_para(url: str) -> dict:
    return perfis().get(_host(url).split(":")[0], {})


def verify_para(url: str):
    """Contexto SSL para o host da URL (True = verificacao padrao do sistema)."""
    cadeia = perfil_para(url).get("cadeia")
    if not cadeia:
        return True
    pem = cadeia if os.path.isabs(cadeia) else os.path.join(_CERTS, cadeia)
    if pem not in _ctx_cache:
        ctx = ssl.create_default_context()
        ctx.load_verify_locations(cafile=pem)
        # o intermediario fica na loja de confianca: aceita a cadeia que termina nele (ja conferido ate a raiz)
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        _ctx_cache[pem] = ctx
    return _ctx_cache[pem]


def _reserva_vez(host: str, ritmo: float) -> float:
    """Reserva o proximo horario livre do site e devolve quanto esperar. O horario fica num arquivo
    com trava, para os varios processos do trabalhador dividirem UM ritmo (e nao um cada)."""
    agora = time.time()
    try:
        import fcntl

        os.makedirs(os.path.dirname(PERFIS_ARQUIVO), exist_ok=True)
        seguro = "".join(c if c.isalnum() or c in ".-" else "_" for c in host)
        with open(os.path.join(os.path.dirname(PERFIS_ARQUIVO), f"ritmo-{seguro}"), "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                texto = f.read().strip()
                vez = max(agora, float(texto) if texto else 0.0)
                f.seek(0)
                f.truncate()
                f.write(repr(vez + ritmo))
                f.flush()
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
        return vez - agora
    except (ImportError, OSError, ValueError):
        with _trava_ritmo:  # sem trava de arquivo (ex.: Windows): vale so dentro do processo
            vez = max(agora, _ultimo_acesso.get(host, 0.0))
            _ultimo_acesso[host] = vez + ritmo
        return vez - agora


def respeitar_ritmo(url: str) -> None:
    """Espera o necessario para nao passar do ritmo (ritmo_s) do perfil do site; sem perfil, nao espera.
    A espera acontece FORA de qualquer trava: um site lento nao segura os outros."""
    ritmo = perfil_para(url).get("ritmo_s")
    if not ritmo:
        return
    espera = _reserva_vez(_host(url), float(ritmo))
    if espera > 0:
        time.sleep(espera)


def _hook_perfil(request) -> None:
    """Roda em TODA requisicao de TODO cliente: cabecalhos extras e ritmo do site, mesmo onde o endereco
    nao foi passado a new_client (o proxy e o certificado, que sao do cliente, ainda pedem o endereco)."""
    url = str(request.url)
    for chave, valor in (perfil_para(url).get("cabecalhos") or {}).items():
        request.headers[chave] = valor
    respeitar_ritmo(url)


def new_client(url: str | None = None, *, interno: bool = False, **kwargs) -> httpx.Client:
    """Cliente HTTP da coleta.

    Com `url`, aplica o perfil do site (certificado intermediario, proxy, cabecalhos, ritmo).
    Todo destino passa pela protecao de rede (app/rede.py): servicos internos, localhost e
    metadados da nuvem ficam de fora, tambem nos redirecionamentos. `interno=True` (so por nome)
    e para os servicos do proprio sistema (Browserless)."""
    kwargs.setdefault("timeout", config.HTTP_TIMEOUT_SECONDS)
    cabecalhos = {"User-Agent": random.choice(USER_AGENTS)}
    proxy = _proxy()
    perfil = perfil_para(url) if url else {}
    proxy = perfil.get("proxy") or proxy
    cabecalhos.update(perfil.get("cabecalhos") or {})
    cabecalhos.update(kwargs.pop("headers", None) or {})
    ganchos = {k: list(v) for k, v in (kwargs.pop("event_hooks", None) or {}).items()}
    ganchos["request"] = [_hook_perfil, *ganchos.get("request", [])]
    if "verify" not in kwargs:
        no_perfil = verify_para(url) if url else True
        # certificado do perfil do site, se houver; senao o contexto TLS do sistema (app/tls.py)
        kwargs["verify"] = no_perfil if (interno or no_perfil is not True) else tls.contexto()
    if not interno:
        if proxy or rede.proxy_do_ambiente():
            # com proxy o IP final e resolvido por ele: confere nome e DNS a cada pedido
            # (inclusive redirecionamento)
            ganchos["request"].insert(0, rede.confere_pedido)
        else:
            # sem proxy: a conexao abre no IP conferido (sem brecha de DNS)
            kwargs.setdefault("transport", rede.TransporteSeguro(verify=kwargs["verify"]))
    return httpx.Client(proxy=proxy, follow_redirects=True, headers=cabecalhos, event_hooks=ganchos, **kwargs)


def _texto_grande(limite: int, url) -> str:
    return (f"a resposta de {url} passou de {limite // (1024 * 1024)} MB (RESPOSTA_MAX_BYTES) — "
            f"página grande demais para ler")


def le_com_teto(resp: httpx.Response, limite: int | None = None, url: str | None = None) -> bytes:
    """Corpo da resposta (aberta com client.stream) ate `limite` bytes; passou
    -> RespostaGrande, sem ler o resto (antes uma pagina sem fim enchia a
    memoria do worker/da API). `url`: a mostrada na mensagem (padrao: a do
    pedido)."""
    limite = limite or config.RESPOSTA_MAX_BYTES
    dito = resp.headers.get("content-length", "")
    if dito.isdigit() and int(dito) > limite:
        raise RespostaGrande(_texto_grande(limite, url or resp.url))
    partes, total = [], 0
    for bloco in resp.iter_bytes():
        total += len(bloco)
        if total > limite:
            raise RespostaGrande(_texto_grande(limite, url or resp.url))
        partes.append(bloco)
    return b"".join(partes)


def texto(resp: httpx.Response, corpo: bytes) -> str:
    """Texto do corpo com a codificacao da resposta (como resp.text)."""
    return corpo.decode(resp.encoding or "utf-8", errors="replace")


def pedido(client: httpx.Client, metodo: str, url: str, limite: int | None = None,
           **extras) -> tuple[httpx.Response, bytes]:
    """Pedido com teto de bytes (le_com_teto). Devolve (resposta, corpo); erro
    HTTP sobe como httpx.HTTPStatusError. `extras`: content=, headers=..."""
    with client.stream(metodo, url, **extras) as resp:
        resp.raise_for_status()
        return resp, le_com_teto(resp, limite)


def get(client: httpx.Client, url: str, limite: int | None = None) -> tuple[httpx.Response, bytes]:
    """GET com teto de bytes — ver pedido()."""
    return pedido(client, "GET", url, limite)


# hosts que nao conectam em http:// mas respondem em https:// (ex.: saude.pa.gov.br):
# depois da primeira vez, vai direto para https e nao espera o timeout a cada pagina.
HOSTS_SO_HTTPS: set[str] = set()


def _host(url: str) -> str:
    return url.split("//", 1)[-1].split("/", 1)[0].lower()


def prefere_https(url: str) -> str:
    if url.startswith("http://") and _host(url) in HOSTS_SO_HTTPS:
        return "https://" + url[len("http://"):]
    return url


def get_com_https(client: httpx.Client, url: str) -> tuple[httpx.Response, bytes]:
    """get() que, se o http:// nao conecta, tenta o mesmo endereco em https://."""
    url = prefere_https(url)
    try:
        return get(client, url)
    except (httpx.ConnectTimeout, httpx.ConnectError):
        if not url.startswith("http://"):
            raise
        res = get(client, "https://" + url[len("http://"):])
        HOSTS_SO_HTTPS.add(_host(url))
        log.info("%s nao conectou em http — passou a usar https", _host(url))
        return res


def fetch_html(url: str, force_render: bool = False) -> str:
    """Baixa o HTML. Se force_render ou a pagina parecer SPA sem links, renderiza via Browserless."""
    if not force_render:
        with new_client() as c:
            resp, corpo = get_com_https(c, url)
            html = texto(resp, corpo)
        if config.RENDER_FALLBACK and "<a " not in html and any(m in html for m in JS_APP_MARKERS):
            log.info("Pagina parece SPA — rerenderizando via Browserless: %s", url)
            return render(url)
        return html
    return render(url)


def _esconde_token(registro: logging.LogRecord) -> bool:
    """O httpx registra cada pedido com o endereco inteiro, inclusive o ?token= do Browserless."""
    texto = registro.getMessage()
    if "token=" in texto:
        registro.msg, registro.args = re.sub(r"token=[^&\s\"']+", "token=***", texto), ()
    return True


logging.getLogger("httpx").addFilter(_esconde_token)


def checa_navegador(resp: httpx.Response) -> None:
    """raise_for_status para o Browserless: o erro padrao do httpx traz o endereco com o ?token=, que iria
    parar na tela e nos registros."""
    if resp.is_success:
        return
    codigo = resp.status_code
    limpo = httpx.Request("POST", str(resp.request.url.copy_with(query=None)))
    raise httpx.HTTPStatusError(f"O navegador do servidor respondeu HTTP {codigo}", request=limpo, response=resp)


def sem_token(texto_: str) -> str:
    """Tira o token do Chrome headless (vai na URL do servico) de um texto."""
    texto_ = re.sub(r"(?i)([?&]token=)[^&\s'\"]+", r"\1***", texto_)
    tok = config.BROWSERLESS_TOKEN
    return texto_.replace(tok, "***") if tok and len(tok) >= 4 else texto_


def _pedido_sem_token(pedido: httpx.Request) -> httpx.Request:
    return httpx.Request(pedido.method, sem_token(str(pedido.url)))


def render(url: str) -> str:
    """Consome o Browserless (headless Chrome) para renderizar a pagina. O
    destino e conferido antes (rede.checa_url), e os pedidos que a pagina faz
    dentro do Chrome para enderecos internos sao recusados
    (rejectRequestPattern). Erro do httpx sobe SEM o token do servico (antes a
    URL com ?token= ia para o log do worker e para o motivo da falha)."""
    rede.checa_url(url)
    try:
        return _render(url)
    except httpx.HTTPStatusError as e:
        pedido = _pedido_sem_token(e.request)
        raise httpx.HTTPStatusError(
            sem_token(str(e)), request=pedido, response=httpx.Response(e.response.status_code, request=pedido),
        ) from None
    except httpx.RequestError as e:
        raise type(e)(sem_token(str(e)), request=_pedido_sem_token(e.request)) from None


def _render(url: str) -> str:
    endpoint = f"{config.BROWSERLESS_URL}/content?token={config.BROWSERLESS_TOKEN}"
    corpo_pedido = {"url": url, "gotoOptions": {"waitUntil": "networkidle2"},
                    "rejectRequestPattern": rede.padroes_chrome()}
    with new_client(interno=True, timeout=config.HTTP_TIMEOUT_SECONDS * 3) as c:
        for _ in range(2):
            with c.stream("POST", endpoint, json=corpo_pedido) as resp:
                if (400 <= resp.status_code < 500 and "rejectRequestPattern" in corpo_pedido
                        and b"rejectRequestPattern" in resp.read()):
                    # versao do Browserless sem a opcao: renderiza sem o filtro
                    log.warning("Browserless nao aceita rejectRequestPattern — sem filtro de enderecos internos "
                                "dentro do Chrome (a rede propria do docker-compose continua valendo)")
                    corpo_pedido.pop("rejectRequestPattern")
                    continue
                resp.raise_for_status()
                return texto(resp, le_com_teto(resp, url=url))
    raise RuntimeError("Browserless recusou o pedido")  # nao chega aqui
