"""
Leitura do DDC (Documento Descritivo de Crédito) do Banco do Brasil em PDF e a
regra de antecipação/liquidação que o banco usa.

Regra do BB (conferida nos DDCs de 01/12/2026, diferença de centavos): o valor
presente de cada parcela "em ser" é a parcela descontada pela TAXA DO CONTRATO
(não o CET), em juros compostos, por um prazo de meses inteiros + dias/30:

    VP = parcela / (1 + i) ** (meses_inteiros + dias_restantes / 30)

onde meses_inteiros é quantos meses cheios cabem entre a data de hoje e o
vencimento, e dias_restantes os dias corridos que sobram. O "saldo para
liquidação antecipada" do DDC é a soma desses valores de todas as parcelas em ser.
"""
import io
import re
from datetime import date, datetime

_MONEY = re.compile(r"\d{1,3}(?:\.\d{3})*,\d{2}")


def _num(s):
    return float(s.replace(".", "").replace(",", "."))


def _dt(s):
    return datetime.strptime(s, "%d/%m/%Y").date()


def _add_meses(d, n):
    import calendar
    t = d.year * 12 + (d.month - 1) + n
    y, m = t // 12, t % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def expoente_banco(hoje, venc):
    """Prazo em meses (inteiros + dias/30) entre hoje e o vencimento, como o BB calcula."""
    if venc <= hoje:
        return 0.0
    m = (venc.year - hoje.year) * 12 + (venc.month - hoje.month)
    while m > 0 and _add_meses(hoje, m) > venc:
        m -= 1
    dias = (venc - _add_meses(hoje, m)).days
    return m + dias / 30.0


def vp_banco(parcela, taxa_pct, hoje, venc):
    i = float(taxa_pct or 0) / 100.0
    if i <= 0:
        return float(parcela)
    return float(parcela) / (1 + i) ** expoente_banco(hoje, venc)


def _texto_pdf(pdf_bytes):
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages)
    except Exception:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(pdf_bytes))
        return "\n".join((p.extract_text() or "") for p in r.pages)


def _linha_apos(linhas, cabecalho):
    for k, l in enumerate(linhas):
        if cabecalho in l and k + 1 < len(linhas):
            return linhas[k + 1]
    return ""


def ler_ddc(pdf_bytes):
    """Extrai os dados do DDC. Levanta ValueError se não parecer um DDC do BB."""
    t = _texto_pdf(pdf_bytes)
    if "Documento Descritivo de Cr" not in t or "Cronograma de presta" not in t:
        raise ValueError("não parece um DDC do Banco do Brasil")
    L = [l.strip() for l in t.splitlines()]

    pos = re.search(r"\d{3}\.\d{3}\.\d{3}-\d{2}\s+(\d\d/\d\d/\d{4})", t)
    posicao = _dt(pos.group(1)) if pos else date.today()

    l_prod = _linha_apos(L, "N.º do contrato")
    tok = l_prod.split()
    contrato = tok[3] if len(tok) > 3 else ""
    produto = " ".join(tok[5:]) if len(tok) > 5 else ""

    datas = re.findall(r"\d\d/\d\d/\d{4}", _linha_apos(L, "Data do contrato"))
    if len(datas) < 3:
        raise ValueError("datas do contrato não encontradas")
    data_contrato, primeiro, ultimo = _dt(datas[0]), _dt(datas[1]), _dt(datas[2])

    l_prazo = _linha_apos(L, "Qtde. de parcelas em ser")
    ints = [int(x) for x in re.findall(r"(?<![\d.,])\d+(?![\d.,])", l_prazo.split(_MONEY.search(l_prazo).group(0))[0])] if _MONEY.search(l_prazo) else []
    parcela = _num(_MONEY.search(l_prazo).group(0)) if _MONEY.search(l_prazo) else 0.0
    qtd = ints[-3] if len(ints) >= 3 else None
    em_ser = ints[-2] if len(ints) >= 2 else None

    v_cet = [_num(x) for x in re.findall(r"\d+(?:\.\d{3})*,\d{2}", _linha_apos(L, "Custo Efetivo Total-CET a.a."))]
    cet = v_cet[-2] if len(v_cet) >= 2 else None
    v_liq = [_num(x) for x in re.findall(r"\d+(?:\.\d{3})*,\d{2}", _linha_apos(L, "Saldo liquidação antecipada"))]
    if len(v_liq) < 4:
        raise ValueError("saldo de liquidação não encontrado")
    saldo_liq, taxa = v_liq[-4], v_liq[-3]

    parcelas = []
    for m in re.finditer(r"^(\d+)\s+(\d\d/\d\d/\d{4})\s+EM SER\s+(" + _MONEY.pattern + r")\s+(" + _MONEY.pattern + r")",
                         t, re.M):
        parcelas.append({"n": int(m.group(1)), "venc": _dt(m.group(2)).isoformat(),
                         "valor": _num(m.group(3)), "atualizado": _num(m.group(4))})
    if not parcelas:
        raise ValueError("cronograma de parcelas não encontrado")
    return {"contrato": contrato, "produto": produto, "posicao": posicao.isoformat(),
            "data_contrato": data_contrato.isoformat(), "primeiro_venc": primeiro.isoformat(),
            "ultimo_venc": ultimo.isoformat(), "dia_venc": ultimo.day,
            "qtd": qtd, "em_ser": em_ser or len(parcelas), "parcela": parcela or parcelas[0]["valor"],
            "taxa": taxa, "cet": cet, "saldo_liq": saldo_liq, "parcelas": parcelas}


def conferir(ddc):
    """Compara o DDC com a regra do banco aplicada pelo app. Devolve o maior erro por parcela e o saldo calculado."""
    hoje = date.fromisoformat(ddc["posicao"])
    soma, pior = 0.0, 0.0
    for p in ddc["parcelas"]:
        v = vp_banco(p["valor"], ddc["taxa"], hoje, date.fromisoformat(p["venc"]))
        soma += v
        pior = max(pior, abs(v - p["atualizado"]))
    return {"saldo_app": round(soma, 2), "saldo_banco": ddc["saldo_liq"],
            "dif_saldo": round(soma - ddc["saldo_liq"], 2), "maior_dif_parcela": round(pior, 2)}
