"""Leitor de .dbc/.dbf do DATASUS, so com a biblioteca padrao (usado pela coleta e pela camada silver)."""

import struct
from typing import Iterator


# ---------------------------------------------------------------- descompressao (blast)
# Port do "blast" do zlib (contrib/blast): PKWARE Data Compression Library.
_LITLEN = (11, 124, 8, 7, 28, 7, 188, 13, 76, 4, 10, 8, 12, 10, 12, 10, 8, 23, 8, 9, 7, 6, 7, 8, 7, 6, 55, 8, 23,
           24, 12, 11, 7, 9, 11, 12, 6, 7, 22, 5, 7, 24, 6, 11, 9, 6, 7, 22, 7, 11, 38, 7, 9, 8, 25, 11, 8, 11,
           9, 12, 8, 12, 5, 38, 5, 38, 5, 11, 7, 5, 6, 21, 6, 10, 53, 8, 7, 24, 10, 27, 44, 253, 253, 253, 252,
           252, 252, 13, 12, 45, 12, 45, 12, 61, 12, 45, 44, 173)
_LENLEN = (2, 35, 36, 53, 38, 23)
_DISTLEN = (2, 20, 53, 230, 247, 151, 248)
_BASE = (3, 2, 4, 5, 6, 7, 8, 9, 10, 12, 16, 24, 40, 72, 136, 264)
_EXTRA = (0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8)
_MAXBITS = 13


def _huffman(rep: tuple) -> tuple[list, list]:
    """Tabela canonica (contagem por comprimento, simbolos ordenados) a partir da
    representacao compacta do blast (cada byte: comprimento no nibble baixo,
    repeticoes-1 no alto)."""
    lengths = []
    for r in rep:
        lengths += [r & 15] * ((r >> 4) + 1)
    count = [0] * (_MAXBITS + 1)
    for ln in lengths:
        count[ln] += 1
    offs = [0] * (_MAXBITS + 2)
    for ln in range(1, _MAXBITS + 1):
        offs[ln + 1] = offs[ln] + count[ln]
    symbol = [0] * len(lengths)
    for sym, ln in enumerate(lengths):
        if ln:
            symbol[offs[ln]] = sym
            offs[ln] += 1
    return count, symbol


_LIT, _LEN, _DIST = _huffman(_LITLEN), _huffman(_LENLEN), _huffman(_DISTLEN)


def blast(data: bytes) -> bytes:
    """Descomprime um fluxo PKWARE DCL. Levanta ValueError se estiver corrompido."""
    if len(data) < 3:
        raise ValueError("fluxo DCL curto demais")
    lit, dict_bits = data[0], data[1]
    if lit > 1 or not 4 <= dict_bits <= 6:
        raise ValueError("cabecalho DCL invalido")
    pos, bitbuf, bitcnt = 2, 0, 0
    out = bytearray()
    n = len(data)

    def bits(need):
        nonlocal pos, bitbuf, bitcnt
        val = bitbuf
        while bitcnt < need:
            if pos >= n:
                raise ValueError("fluxo DCL truncado")
            val |= data[pos] << bitcnt
            pos += 1
            bitcnt += 8
        bitbuf = val >> need
        bitcnt -= need
        return val & ((1 << need) - 1)

    def decode(tab):
        count, symbol = tab
        code = first = index = 0
        for ln in range(1, _MAXBITS + 1):
            code |= bits(1) ^ 1
            c = count[ln]
            if code - c < first:
                return symbol[index + (code - first)]
            index += c
            first += c
            first <<= 1
            code <<= 1
        raise ValueError("codigo DCL invalido")

    while True:
        if bits(1):  # par comprimento/distancia
            s = decode(_LEN)
            length = _BASE[s] + bits(_EXTRA[s])
            if length == 519:
                break
            extra = 2 if length == 2 else dict_bits
            dist = (decode(_DIST) << extra) + bits(extra) + 1
            if dist > len(out):
                raise ValueError("distancia DCL alem do inicio")
            start = len(out) - dist
            if dist >= length:
                out += out[start:start + length]
            else:  # sobreposicao: repete o trecho
                for i in range(length):
                    out.append(out[start + i])
        else:
            out.append(decode(_LIT) if lit else bits(8))
    return bytes(out)


def dbc_para_dbf(dados: bytes) -> bytes:
    """Um .dbc e o cabecalho do .dbf (tamanho nos bytes 8-9) + 4 bytes de CRC + o
    resto do .dbf comprimido."""
    if len(dados) < 12:
        raise ValueError("arquivo .dbc curto demais")
    tam_cab = struct.unpack("<H", dados[8:10])[0]
    return dados[:tam_cab] + blast(dados[tam_cab + 4:])


def linhas_dbf(dbf: bytes) -> Iterator[dict]:
    """Linhas do .dbf (todas as colunas como texto, sem interpretar tipos — os dados
    do DATASUS trazem datas e numeros fora do padrao)."""
    n_reg, tam_cab, tam_reg = struct.unpack("<IHH", dbf[4:12])
    # numero de colunas pelo tamanho do cabecalho (32 + 32 por coluna + 1 de terminador): alguns
    # arquivos (CNES/ST) trazem o byte terminador zerado em vez de 0x0D, entao nao se pode contar com ele
    campos, pos = [], 32
    for _ in range((tam_cab - 33) // 32):
        nome = dbf[pos:pos + 11].split(b"\x00")[0].decode("latin-1")
        campos.append((nome, dbf[pos + 16]))  # nome, tamanho
        pos += 32
    nomes = [c[0] for c in campos]
    off = [0]
    for _, tam in campos:
        off.append(off[-1] + tam)
    base = tam_cab
    for i in range(n_reg):
        reg = dbf[base + i * tam_reg: base + (i + 1) * tam_reg]
        if not reg or reg[0] == 0x2A:  # registro apagado
            continue
        reg = reg[1:]
        yield {nomes[j]: reg[off[j]:off[j + 1]].decode("latin-1").strip() for j in range(len(nomes))}
