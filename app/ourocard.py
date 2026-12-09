"""
Compras no Ourocard (Banco do Brasil) — Visa e Mastercard → lançamento na hora.

Mesmo fluxo da Carteira do Google (app/carteira.py): o MacroDroid lê a
notificação do app Ourocard / app BB (ou o SMS "BB avisa") e faz um POST em
/carteira/ourocard?token=... (o mesmo token da Carteira). Aqui só muda a
LEITURA do texto e a escolha do cartão:
  - o Ourocard mostra o final do cartão FÍSICO e a bandeira (Visa/Master);
  - às vezes diz o nº de parcelas ("em 3x") — aí já lançamos parcelado;
  - "Limite disponível R$ ..." / "Saldo R$ ..." no texto não é o valor da compra;
  - nunca usa o "cartão padrão" da Carteira (que é o da Caixa).
O lançamento fica com origem="carteira" (= veio de notificação do celular),
aguardando o Open Finance confirmar, igual à Carteira.
"""
import re
from decimal import Decimal, InvalidOperation

MARCA_AGUARDANDO = "💳 Ourocard (BB) — aguardando confirmação do Open Finance"
MARCA_CONFIRMADO = "💳 Ourocard (BB) — ✓ confirmado pelo Open Finance"
LOJA_PADRAO = "Compra Ourocard"

# Reconhece que a notificação é do Ourocard/BB (quando chega pelo webhook geral)
RX_APP_OUROCARD = re.compile(r"ourocard|banco do brasil|^bb\b|\bbb\b|\bapp bb\b", re.IGNORECASE)
RX_TEXTO_OUROCARD = re.compile(r"ourocard|bb avisa|banco do brasil", re.IGNORECASE)

_VALOR = r"(\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}|\d+\.\d{2})"
_RX_VALOR = re.compile(r"(?:R\s?\$|\bRS)\s*" + _VALOR, re.IGNORECASE)
_RX_VALOR_SOLTO = re.compile(r"(?<![\d.,/])(\d{1,3}(?:\.\d{3})*,\d{2})(?![\d/])")
# Valores que NÃO são a compra (limite, saldo, fatura)
_RX_ANTES_NAO_COMPRA = re.compile(
    r"(limite|saldo|dispon[ií]vel|fatura|total gasto|gastos? no m[eê]s)[^R\d]{0,25}$",
    re.IGNORECASE)
_RX_FINAL = re.compile(
    r"(?:final\s*[:\-]?\s*(?:em\s*)?(\d{4})\b)"
    r"|(?:[•·*∙●.xX]{2,}\s*(\d{4})\b)"
    r"|(?:terminad[oa]\s*em\s*(\d{4})\b)",
    re.IGNORECASE)
_RX_BANDEIRA = re.compile(r"\b(visa|master\s*card|mastercard|master|elo)\b", re.IGNORECASE)
_RX_PARCELAS = re.compile(
    r"(?:\bem|parcelad[oa]\s+em|,)?\s*\b(\d{1,2})\s*(?:x\b|vezes\b|parcelas\b)", re.IGNORECASE)
_RX_NAO_COMPRA = re.compile(
    r"estorn|reembols|recusad|negad|n[aã]o (?:foi )?aprovad|n[aã]o autorizad|cancelad|devolu|"
    r"cashback|fatura (?:fechou|fechada|dispon|vence|est[aá])|pagamento (?:da fatura|recebido|efetuado)|"
    r"\bsaque\b|desbloque|bloquead|cart[aã]o virtual criado|senha|"
    r"compra (?:no |com |na fun[cç][aã]o )?d[eé]bito|\bd[eé]bito\b(?!.*cr[eé]dito)",
    re.IGNORECASE)
_TITULO_GENERICO = re.compile(
    r"^(ourocard( visa| master(card)?| elo)?|bb|banco do brasil|app bb|bb avisa|"
    r"compra( aprovada| realizada| efetuada| no cr[eé]dito)?|nova compra|alerta( de compra)?|"
    r"transa[cç][aã]o( aprovada)?|aviso( de compra)?|cart[aã]o( de cr[eé]dito)?)\W*$",
    re.IGNORECASE)
# Onde termina o nome da loja
_FIM_LOJA = (r"(?=\s+(?:com|usando|pelo|pela|no\s+cart\w*|na\s+fun\w*|cart[aã]o|cartao|final|via|foi|"
             r"aprovad\w*|realizad\w*|efetuad\w*|em\s+\d{1,2}/\d{1,2}\b|em\s+\d{1,2}\s*x|no\s+dia|dia\s+\d+|"
             r"[àa]s\s+\d+|data|valor|de\s+R\$|R\$|RS\s)\b|\s+-\s+|\s+\d{1,2}/\d{1,2}|"
             r"\s+\d{1,2}[:h]\d{2}|[,;|]|\.\s|\.$|$)")
_RX_LOJA_ROTULO = re.compile(
    r"(?:estabelecimento|local|loja|lojista)\s*[:\-]\s*(.+?)" + _FIM_LOJA, re.IGNORECASE)
_RX_LOJA_ANTES = re.compile(
    r"compra(?:\s+(?:aprovada|realizada|efetuada))?\s+(?:em|na|no)\s+(?!\d|valor\b)(.+?)"
    r"(?=\s+(?:de|no\s+valor(?:\s+de)?|valor|por)\s+(?:R\s?\$|RS)|\s+(?:R\s?\$|RS)\s*\d)",
    re.IGNORECASE)
_PALAVRAS_NAO_LOJA = re.compile(
    r"^(aprovad[oa]|realizad[oa]|efetuad[oa]|compra|cr[eé]dito|no cr[eé]dito|[àa] vista|"
    r"ourocard|visa|master(card)?|elo|final|cart[aã]o|parcelad[oa]|valor|no valor)$", re.IGNORECASE)


def _valor_br(bruto):
    s = bruto.strip()
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        v = Decimal(s).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return v if v > 0 else None


def _limpar(s):
    s = re.sub(r"\s+", " ", (s or "")).strip(" -–—:·•.,*")
    s = _RX_VALOR.sub("", s)
    s = re.sub(r"\b(?:em\s+)?\d{1,2}\s*x\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^(?:em|na|no|para|-)\s+", "", s.strip(" -–—:·•.,*"), flags=re.IGNORECASE)
    return s.strip(" -–—:·•.,*")[:160]


_RX_NAO_EH_LOJA = re.compile(r"ourocard|\bcart[aã]o\b|\bcartao\b|\bfinal\b|^seu\b", re.IGNORECASE)


def _loja_ok(s):
    return bool(s) and not _RX_NAO_EH_LOJA.search(s) and not re.fullmatch(r"[\d\s•·*./:,x-]+", s, re.IGNORECASE) \
        and not _PALAVRAS_NAO_LOJA.match(s) and len(s) >= 2


def _achar_valor(junto):
    """Primeiro valor que não seja limite/saldo/fatura. Devolve (valor, match)."""
    for rx in (_RX_VALOR, _RX_VALOR_SOLTO):
        for m in rx.finditer(junto):
            if _RX_ANTES_NAO_COMPRA.search(junto[max(0, m.start() - 40):m.start()]):
                continue
            v = _valor_br(m.group(1))
            if v:
                return v, m
    return None, None


def _bandeira(junto):
    m = _RX_BANDEIRA.search(junto)
    if not m:
        return None
    b = m.group(1).lower().replace(" ", "")
    return "master" if b.startswith("master") else b


def _parcelas(junto):
    for m in _RX_PARCELAS.finditer(junto):
        n = int(m.group(1))
        if 2 <= n <= 48:
            return n
    return 1


def _loja(titulo, texto, junto, m_valor):
    # 1) "Estabelecimento: PADARIA X" / "Local: ..."
    m = _RX_LOJA_ROTULO.search(junto)
    if m and _loja_ok(_limpar(m.group(1))):
        return _limpar(m.group(1))
    # 2) "Compra aprovada em PADARIA X no valor de R$ 10,00"
    for parte in (texto, titulo):
        m = _RX_LOJA_ANTES.search(parte or "")
        if m and _loja_ok(_limpar(m.group(1))):
            return _limpar(m.group(1))
    # 3) Logo depois do valor: "R$ 45,90 em PADARIA X" / "RS 119,76 PADARIA X cartao final"
    #    / "- R$ 45,90 - PADARIA X - 08/12"
    if m_valor is not None:
        resto = junto[m_valor.end():]
        resto = re.sub(r"^\s*(?:[-–—,:]\s*)?(?:(?:em|parcelad[oa] em)\s+\d{1,2}\s*x\s*)?", "", resto,
                       flags=re.IGNORECASE)
        resto = re.sub(r"^(?:foi\s+)?(?:aprovad[oa]|realizad[oa]|efetuad[oa])\s*", "", resto,
                       flags=re.IGNORECASE)
        resto = re.sub(r"^(?:[-–—,:]\s*)?(?:em|na|no|para)\s+(?!\d)", "", resto.strip(),
                       flags=re.IGNORECASE)
        m = re.match(r"(.+?)" + _FIM_LOJA, resto.strip(" -–—,:"), re.IGNORECASE)
        if m and _loja_ok(_limpar(m.group(1))):
            return _limpar(m.group(1))
    # 4) Título com o nome da loja
    if titulo and not _RX_VALOR.search(titulo) and not _TITULO_GENERICO.match(titulo.strip()) \
            and not RX_TEXTO_OUROCARD.search(titulo):
        cand = _limpar(titulo)
        if _loja_ok(cand):
            return cand
    return None


def interpretar(titulo, texto):
    """Devolve dict(valor, loja, final, bandeira, parcelas, motivo_ignorar)."""
    from app.carteira import desembrulhar
    titulo, texto = desembrulhar(titulo, texto)
    junto = f"{titulo}\n{texto}".strip()
    base = {"valor": None, "loja": None, "final": None, "bandeira": _bandeira(junto),
            "parcelas": 1, "motivo_ignorar": None}

    if _RX_NAO_COMPRA.search(junto):
        base["motivo_ignorar"] = "não parece compra no crédito (estorno, recusa, débito, aviso etc.)"
        return base

    valor, m_valor = _achar_valor(junto)
    f = _RX_FINAL.search(junto)
    base.update(
        valor=valor,
        final=next((g for g in f.groups() if g), None) if f else None,
        parcelas=_parcelas(junto),
        loja=_loja(titulo, texto, junto, m_valor) or LOJA_PADRAO,
        motivo_ignorar=None if valor else "valor não encontrado no texto",
    )
    return base


def eh_ourocard(titulo, texto, app_origem):
    """True se a notificação que chegou no webhook geral é do Ourocard/BB."""
    app_origem = (app_origem or "").strip()
    if app_origem:
        if re.search(r"carteira|wallet|google pay", app_origem, re.IGNORECASE):
            return False
        if RX_APP_OUROCARD.search(app_origem):
            return True
    return bool(RX_TEXTO_OUROCARD.search(f"{titulo}\n{texto}"))


def resolver_cartao(user_id, cfg, final, bandeira=None):
    """Cartão do app: pelo final (tabela da tela / final cadastrado / Open Finance)
    e, se não der, pela bandeira (cartão BB/Ourocard com 'Visa' ou 'Master' no nome).
    Nunca cai no cartão padrão da Carteira."""
    from app.carteira import mapa
    from app.models import Card, PluggyAccountLink
    if final:
        cid = mapa(cfg).get(final)
        if cid:
            c = Card.query.filter_by(id=cid, user_id=user_id).first()
            if c:
                return c
        c = Card.query.filter_by(user_id=user_id, last_digits=final, is_active=True).first()
        if c:
            return c
        link = PluggyAccountLink.query.filter_by(user_id=user_id, number_last4=final).first()
        if link and link.card:
            return link.card
    if bandeira:
        ativos = Card.query.filter_by(user_id=user_id, is_active=True).all()
        rx_b = re.compile(r"master" if bandeira == "master" else rf"\b{bandeira}\b", re.IGNORECASE)
        rx_bb = re.compile(r"\bbb\b|ourocard|brasil", re.IGNORECASE)
        da_bandeira = [c for c in ativos if rx_b.search(c.name or "")]
        do_bb = [c for c in da_bandeira if rx_bb.search(c.name or "")]
        if len(do_bb) == 1:
            return do_bb[0]
        if not do_bb and len(da_bandeira) == 1:
            return da_bandeira[0]
    return None
