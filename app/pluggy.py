"""
Integração Open Finance via Pluggy (conector Meu Pluggy).

Credenciais SÓ por variável de ambiente (Railway > Variables):
    PLUGGY_CLIENT_ID
    PLUGGY_CLIENT_SECRET
Nunca são enviadas ao navegador.

Fluxo:
  1. Usuário conecta o banco no widget Pluggy Connect (escolhendo "MeuPluggy").
  2. O app salva o item_id e lista os cartões de crédito da conexão.
  3. Usuário liga cada cartão Pluggy a um Card do app.
  4. Todo dia (ou no botão "Sincronizar agora") as compras novas entram como
     lote "em_avaliacao" — a mesma tela de revisão usada na importação por PDF.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

PLUGGY_API = "https://api.pluggy.ai"
JOB_NAME = "pluggy_sync"


class PluggyError(Exception):
    pass


# ── Cliente HTTP ─────────────────────────────────────────────────────────────

def _request(method, path, api_key=None, body=None, params=None):
    url = f"{PLUGGY_API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["X-API-KEY"] = api_key
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        detalhe = e.read().decode(errors="ignore")[:300]
        raise PluggyError(f"Pluggy {method} {path} → HTTP {e.code}: {detalhe}") from e
    except urllib.error.URLError as e:
        raise PluggyError(f"Pluggy inacessível: {e.reason}") from e


def configurado():
    return bool(os.environ.get("PLUGGY_CLIENT_ID") and os.environ.get("PLUGGY_CLIENT_SECRET"))


def get_api_key():
    """Troca as credenciais por uma API key temporária (lado servidor)."""
    if not configurado():
        raise PluggyError("PLUGGY_CLIENT_ID / PLUGGY_CLIENT_SECRET não configurados no Railway")
    resp = _request("POST", "/auth", body={
        "clientId": os.environ["PLUGGY_CLIENT_ID"],
        "clientSecret": os.environ["PLUGGY_CLIENT_SECRET"],
    })
    return resp["apiKey"]


# Conector MeuPluggy: o único que acessa bancos reais sem o plano comercial.
# Pode ser trocado pela variável PLUGGY_CONNECTOR_IDS no Railway (ex.: "200").
MEUPLUGGY_CONNECTOR_ID = 200


def connector_ids():
    bruto = os.environ.get("PLUGGY_CONNECTOR_IDS", str(MEUPLUGGY_CONNECTOR_ID))
    return [int(x) for x in bruto.replace(" ", "").split(",") if x.isdigit()]


def create_connect_token(client_user_id=None, item_id=None):
    api_key = get_api_key()
    options = {}
    if client_user_id:
        options["clientUserId"] = str(client_user_id)
    body = {"options": options} if options else {}
    if item_id:  # reconectar/renovar consentimento de um item existente
        body["itemId"] = item_id
    return _request("POST", "/connect_token", api_key=api_key, body=body)["accessToken"]


def get_item(api_key, item_id):
    return _request("GET", f"/items/{item_id}", api_key=api_key)


def list_credit_accounts(api_key, item_id):
    resp = _request("GET", "/accounts", api_key=api_key,
                    params={"itemId": item_id, "type": "CREDIT"})
    return resp.get("results", [])


def list_investments(api_key, item_id):
    """GET /investments do item (todas as páginas)."""
    out, page = [], 1
    while True:
        resp = _request("GET", "/investments", api_key=api_key,
                        params={"itemId": item_id, "pageSize": 200, "page": page})
        out.extend(resp.get("results", []))
        if page >= int(resp.get("totalPages") or 1):
            return out
        page += 1


def _dec(v):
    try:
        return None if v is None else Decimal(str(round(float(v), 2)))
    except (TypeError, ValueError):
        return None


def _taxa_txt(inv):
    rate, rtype, fixed = inv.get("rate"), inv.get("rateType"), inv.get("fixedAnnualRate")
    if rate is not None and rtype:
        txt = f"{rate:g}% {rtype}"
        if fixed:
            txt += f" + {fixed:g}% a.a."
        return txt[:80]
    if fixed:
        return f"{fixed:g}% a.a. (pré)"[:80]
    if inv.get("annualRate") is not None:
        return f"{inv['annualRate']:g}% a.a."
    return None


def sincronizar_investimentos(api_key, item):
    """Atualiza as posições de investimento de um item. Devolve quantas posições vieram."""
    from app import db
    from app.models import PluggyInvestimento
    lista = list_investments(api_key, item.item_id)
    vistos = set()
    for inv in lista:
        iid = inv.get("id")
        if not iid:
            continue
        vistos.add(iid)
        p = PluggyInvestimento.query.filter_by(investment_id=iid).first()
        if not p:
            p = PluggyInvestimento(investment_id=iid, user_id=item.user_id, pluggy_item_id=item.id)
            db.session.add(p)
        venc = _data(inv.get("dueDate")) if inv.get("dueDate") else None
        p.nome = (inv.get("name") or inv.get("code") or "Investimento")[:200]
        p.tipo = (inv.get("type") or "")[:40] or None
        p.subtipo = (inv.get("subtype") or "")[:60] or None
        p.instituicao = ((inv.get("institution") or {}).get("name") or inv.get("issuer")
                         or item.connector_name or "")[:120] or None
        p.saldo = _dec(inv.get("balance") if inv.get("balance") is not None else inv.get("amount"))
        p.bruto = _dec(inv.get("amount"))
        p.aplicado = _dec(inv.get("amountOriginal"))
        p.rendimento = _dec(inv.get("amountProfit"))
        p.impostos = _dec((inv.get("taxes") or 0) + (inv.get("taxes2") or 0)) if (inv.get("taxes") or inv.get("taxes2")) else None
        p.taxa_txt = _taxa_txt(inv)
        p.vencimento = venc
        p.rent_mes = inv.get("lastMonthRate")
        p.rent_12m = inv.get("lastTwelveMonthsRate")
        p.status = (inv.get("status") or "")[:20] or None
        p.atualizado_em = datetime.utcnow()
    # posições que sumiram da corretora/banco: resgatadas
    for p in PluggyInvestimento.query.filter_by(pluggy_item_id=item.id).all():
        if p.investment_id not in vistos and p.status != "TOTAL_WITHDRAWAL":
            p.status = "TOTAL_WITHDRAWAL"
            p.saldo = Decimal("0")
    db.session.flush()
    return len(lista)


def registrar_saldo_investimentos(user_id):
    """Guarda o total investido de hoje (uma linha por dia)."""
    from app import db
    from app.models import PluggyInvestimento, InvestimentoSaldoDia
    total = sum(float(p.saldo or 0) for p in PluggyInvestimento.query.filter_by(user_id=user_id).all()
                if p.status != "TOTAL_WITHDRAWAL")
    hoje = date.today()
    r = InvestimentoSaldoDia.query.filter_by(user_id=user_id, data=hoje).first()
    if not r:
        r = InvestimentoSaldoDia(user_id=user_id, data=hoje, total=0)
        db.session.add(r)
    r.total = Decimal(str(round(total, 2)))
    db.session.commit()


def atualizar_investimentos_usuario(user_id, relatorio=None):
    """Só os investimentos de todas as conexões do usuário (botão Atualizar do menu Investimentos)."""
    from app import db
    from app.models import PluggyItem
    relatorio = [] if relatorio is None else relatorio
    api_key = get_api_key()
    for item in PluggyItem.query.filter_by(user_id=user_id).all():
        try:
            n = sincronizar_investimentos(api_key, item)
            # o que essa conexão traz (para saber de qual banco ela é)
            try:
                contas = _request("GET", "/accounts", api_key=api_key, params={"itemId": item.item_id}).get("results", [])
                desc = ", ".join(sorted({(a.get("marketingName") or a.get("name") or a.get("type") or "?")[:40]
                                         for a in contas})) or "nenhuma conta"
            except PluggyError:
                desc = "contas não consultadas"
            relatorio.append({"tipo": "info", "texto":
                f"{item.connector_name or 'Conexão'} ({desc}): {n} posição(ões) de investimento."})
            db.session.commit()
        except PluggyError as e:
            db.session.rollback()
            relatorio.append({"tipo": "erro", "texto": f"{item.connector_name or 'Conexão'}: {e}"})
    registrar_saldo_investimentos(user_id)
    return relatorio


def list_transactions(api_key, account_id, date_from, date_to):
    """Todas as transações da conta no período.

    Usa GET /v2/transactions (paginação por cursor); o GET /transactions antigo
    foi desativado pela Pluggy (HTTP 410).
    """
    params = {
        "accountId": account_id,
        "dateFrom": date_from.isoformat()[:10],
        "dateTo": date_to.isoformat()[:10],
    }
    todas, vistos = [], set()
    while True:
        resp = _request("GET", "/v2/transactions", api_key=api_key, params=params)
        todas.extend(resp.get("results") or [])
        prox = resp.get("next")
        if not prox:
            return todas
        # "next" é uma query string pronta; pegamos só o cursor "after"
        after = urllib.parse.parse_qs(str(prox).lstrip("?")).get("after", [None])[0]
        if not after or after in vistos:  # proteção contra laço infinito
            return todas
        vistos.add(after)
        params = {**params, "after": after}


# ── Cadastro de conexões ─────────────────────────────────────────────────────

def registrar_item(user_id, item_id):
    """Salva a conexão recém-criada no widget e cria os vínculos de cartão."""
    from app import db
    from app.models import PluggyItem, PluggyAccountLink

    api_key = get_api_key()
    info = get_item(api_key, item_id)
    item = PluggyItem.query.filter_by(item_id=item_id).first()
    if item and item.user_id != user_id:
        raise PluggyError("Esta conexão pertence a outro usuário")
    if not item:
        item = PluggyItem(user_id=user_id, item_id=item_id)
        db.session.add(item)
    item.connector_name = (info.get("connector") or {}).get("name") or item.connector_name
    item.status = info.get("status")
    db.session.flush()

    novos = 0
    for acc in list_credit_accounts(api_key, item_id):
        link = PluggyAccountLink.query.filter_by(account_id=acc["id"]).first()
        if link:
            continue
        numero = str(acc.get("number") or "")
        db.session.add(PluggyAccountLink(
            user_id=user_id,
            pluggy_item_id=item.id,
            account_id=acc["id"],
            account_name=(acc.get("marketingName") or acc.get("name") or "Cartão")[:160],
            number_last4=numero[-4:] if numero else None,
            sync_from=date.today(),
        ))
        novos += 1
    db.session.commit()
    return item, novos


# ── Sincronização ────────────────────────────────────────────────────────────

_RX_PAGAMENTO = re.compile(r"PAGAMENTO|\bPGTO\b|OBRIGADO PELO PAG", re.I)


def _motivo_ignorar(tx):
    """None se for compra/crédito a importar; senão, o motivo de ignorar."""
    # Compras PENDING (fatura aberta no Open Finance) também são importadas;
    # a duplicidade quando viram POSTED é barrada pelo dedup (descrição, valor, data).
    valor = float(tx.get("amount") or 0)
    desc = tx.get("description") or ""
    # Pagamento da fatura nunca entra; estornos, ajustes e "IOF Zero" entram
    # como crédito (valor negativo), porque abatem o total da fatura.
    if valor == 0 or _RX_PAGAMENTO.search(desc):
        return "pagamento/estorno"
    return None


def _eh_credito(tx):
    """Em conta de cartão na Pluggy: valor positivo = compra; negativo = crédito,
    salvo quando o banco marca como DEBIT (alguns bancos invertem o sinal)."""
    valor = float(tx.get("amount") or 0)
    return valor < 0 and (tx.get("type") or "").upper() != "DEBIT"


def _valor_em_reais(tx):
    """Compra internacional: a Pluggy manda `amount` na moeda original (ex.: USD)
    e o valor convertido em `amountInAccountCurrency`. O que vai à fatura é o
    valor em reais."""
    moeda = (tx.get("currencyCode") or "BRL").upper()
    conv = tx.get("amountInAccountCurrency")
    if moeda != "BRL" and conv not in (None, ""):
        return abs(float(conv))
    return abs(float(tx.get("amount") or 0))


def _eh_compra(tx):
    return _motivo_ignorar(tx) is None


def _data(s):
    if not s:
        return None
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).date()


def _duplicata_existente(card, valor, entry_date, desc, total_parc, parc_no,
                         billing_month, ids_vivos, desde):
    """Lançamento já existente que é esta mesma compra com outro nome, ou None.
    Não casa com lançamento de outra transação que o banco ainda informa."""
    from app.utils import achar_duplicata

    def _outra_tx_real(e):
        if not e.pluggy_tx_id:
            return False
        if e.pluggy_tx_id in ids_vivos:
            return True
        # Fora da janela consultada não dá para saber se a tx sumiu: não mexe
        return not e.entry_date or e.entry_date < desde

    return achar_duplicata(card.id, valor, entry_date, desc, total_parc, parc_no,
                           billing_month, ignorar=_outra_tx_real)


def sincronizar_link(api_key, link, diag=None):
    """Importa compras novas de um cartão vinculado. Retorna (batch_id, qtde).

    Se `diag` (dict) for passado, é preenchido com as contagens do que veio da Pluggy.
    """
    if diag is None:
        diag = {}
    from app import db
    from app.models import CardEntry
    from app.routes.cards import finalizar_lote
    from app.utils import get_billing_month, get_open_billing_month

    card = link.card
    if not card:
        return None, 0
    from app import cartao_adicional as _cad
    if _cad.final_ignorado(link.number_last4):
        # A conta inteira é do cartão adicional: nada entra nos gastos
        diag.update(desde=link.sync_from or date.today(), recebidas=0, importadas=0,
                    ja_importadas=0, pendentes=0, pagamentos=0, ja_lancadas=0,
                    cartao_adicional_conta=True)
        return None, 0

    ate = date.today()
    desde = link.sync_from or (ate - timedelta(days=30))
    txs = list_transactions(api_key, link.account_id, desde, ate)
    diag.update(desde=desde, recebidas=len(txs), importadas=0, ja_importadas=0,
                pendentes=0, pagamentos=0, ja_lancadas=0)

    ids_existentes = {
        r[0] for r in db.session.query(CardEntry.pluggy_tx_id)
        .filter(CardEntry.card_id == card.id, CardEntry.pluggy_tx_id.isnot(None)).all()
    }
    # Dedup "suave" contra lançamentos manuais/PDF: (descrição, valor, data)
    # Transações que o banco informa agora: um lançamento com um desses ids é
    # outra compra real (não duplicata), mesmo com valor e data iguais.
    ids_vivos = {tx["id"] for tx in txs}

    # Dedup "suave" contra lançamentos manuais/PDF: (descrição, valor, data).
    # Conta quantos há de cada (duas compras iguais no mesmo dia são normais:
    # café, IOF) e não conta os que já são outra transação viva do banco.
    from collections import Counter as _Counter
    existentes_suaves = _Counter(
        (e.description[:40].upper().strip(), str(round(float(e.amount), 2)), e.entry_date)
        for e in CardEntry.query.filter(
            CardEntry.card_id == card.id,
            CardEntry.entry_date >= desde,
            CardEntry.status != "excluido",
        ).all()
        if not (e.pluggy_tx_id and e.pluggy_tx_id in ids_vivos)
    )

    batch_id = "of" + uuid.uuid4().hex[:6]
    qtde = 0
    _carteira_casados = []
    for tx in txs:
        if _cad.tx_pluggy_ignorada(tx):
            # Cartão adicional (ex.: final 2880): fora dos gastos. Se já tinha
            # entrado antes desta regra, o lançamento é excluído.
            diag["cartao_adicional"] = diag.get("cartao_adicional", 0) + 1
            if tx["id"] in ids_existentes:
                for _e in CardEntry.query.filter(CardEntry.card_id == card.id,
                                                 CardEntry.pluggy_tx_id == tx["id"]).all():
                    if _cad.excluir_lancamento(_e, _cad.final_da_tx_pluggy(tx)):
                        diag["cartao_adicional_excluidos"] = diag.get("cartao_adicional_excluidos", 0) + 1
            continue
        if tx["id"] in ids_existentes:
            diag["ja_importadas"] += 1
            continue
        motivo = _motivo_ignorar(tx)
        if motivo:
            diag["pagamentos"] += 1
            continue
        meta = tx.get("creditCardMetadata") or {}
        entry_date = _data(tx.get("date")) or ate
        valor = Decimal(str(_valor_em_reais(tx))).quantize(Decimal("0.01"))
        if valor <= 0:
            continue
        credito = _eh_credito(tx)
        if credito:
            valor = -valor
        desc = (tx.get("description") or tx.get("descriptionRaw") or "Sem descrição").strip()[:160]
        # Compra que já entrou pela notificação da Carteira do Google: só confirma
        _tp = int(meta.get("totalInstallments") or 1)
        _pn = int(meta.get("installmentNumber") or 1)
        if _pn == 1 and not credito:
            from app.carteira import casar_com_pluggy as _ccp
            _casado = _ccp(card, valor, entry_date, tx["id"], _tp, _pn, desc=desc)
            if _casado:
                _carteira_casados.append(_casado)
                ids_existentes.add(tx["id"])
                diag["confirmadas_carteira"] = diag.get("confirmadas_carteira", 0) + 1
                continue
        _ks = (desc[:40].upper(), str(round(float(valor), 2)), entry_date)
        if existentes_suaves.get(_ks, 0) > 0:
            existentes_suaves[_ks] -= 1
            diag["ja_lancadas"] += 1
            continue

        total_parc = int(meta.get("totalInstallments") or 1)
        parc_no = int(meta.get("installmentNumber") or 1)
        yr, mo = get_billing_month(entry_date, card.closing_day)
        from app.utils import (ajustar_fatura_por_fechamento as _afpf, add_meses_bm as _amb,
                               e_encargo_fatura as _eef, fechamentos_usuario as _fu)
        _bm_calc = f"{yr}-{mo:02d}"
        # Parcela K/N vem com a data da compra original: a fatura é a da compra + (K-1)
        if total_parc > 1 and parc_no > 1 and entry_date < ate - timedelta(days=45):
            _bm_calc = _amb(_bm_calc, parc_no - 1)
        _bm_aj = _afpf(link.user_id, entry_date, _bm_calc, permitir_recuar=True,
                       description=desc)
        if _eef(desc) and _fu(link.user_id).get(_bm_aj) == entry_date:
            # Multa/juros lançados no dia do fechamento: ficam na fatura que fechou
            billing_month = _bm_aj
        else:
            # Recuo = a fatura anterior fechou depois da compra: fica nela mesmo fechada
            billing_month = (_bm_aj if _bm_aj < _bm_calc
                             else get_open_billing_month(link.user_id, _bm_aj))
        # Parcela 2+ só é ignorada se a série já tem essa parcela (gerada a partir
        # da 1ª). Compra antiga cuja 1ª parcela nunca entrou no app é importada a
        # partir da parcela atual, e as seguintes são geradas dela.
        if total_parc > 1 and parc_no > 1:
            from app.utils import parcela_ja_lancada as _pjl
            if _pjl(card.id, link.user_id, desc, total_parc, parc_no, valor, billing_month):
                diag["parcelas_seguintes"] = diag.get("parcelas_seguintes", 0) + 1
                ids_existentes.add(tx["id"])
                continue

        # Mesma compra já lançada com outro nome (Carteira/Ourocard/PDF, ou a versão
        # PENDENTE desta compra, que muda de id ao ser postada): só confirma.
        _dup = _duplicata_existente(card, valor, entry_date, desc, total_parc, parc_no,
                                    billing_month, ids_vivos, desde)
        if _dup:
            from app import carteira as _cart, ourocard as _ouro
            _dup.pluggy_tx_id = tx["id"]
            _n = (_dup.notes or "").replace(" (compra pendente na fatura)", "")
            _n = _n.replace(_cart.MARCA_AGUARDANDO, _cart.MARCA_CONFIRMADO)
            _n = _n.replace(_ouro.MARCA_AGUARDANDO, _ouro.MARCA_CONFIRMADO)
            _dup.notes = (_n + f" · ✓ mesma compra no Open Finance: {desc}")[:2000]
            ids_existentes.add(tx["id"])
            diag["ja_lancadas"] += 1
            diag["duplicatas_evitadas"] = diag.get("duplicatas_evitadas", 0) + 1
            continue

        db.session.add(CardEntry(
            card_id=card.id,
            user_id=link.user_id,
            description=desc,
            amount=valor,
            entry_date=entry_date,
            kind="parcelado" if total_parc > 1 else "pontual",
            installments=total_parc,  # crédito: valor negativo abate a fatura
            installment_no=parc_no,
            category="A classificar",
            status="em_avaliacao",
            batch_id=batch_id,
            billing_month=billing_month,
            pluggy_tx_id=tx["id"],
            notes=("Crédito/estorno · " if credito else "") + "Importado via Open Finance" + (
                " (compra pendente na fatura)" if (tx.get("status") or "").upper() == "PENDING" else ""),
        ))
        ids_existentes.add(tx["id"])
        if (tx.get("status") or "").upper() == "PENDING":
            diag["pendentes"] += 1
        qtde += 1

    diag["importadas"] = qtde
    if diag.get("confirmadas_carteira"):
        db.session.flush()
    if qtde:
        db.session.flush()
        finalizar_lote(card.id, batch_id, link.user_id)  # parcelas planejadas + regras
    db.session.commit()
    try:
        from app.carteira import reparar_parcelados_da_carteira
        _rep = reparar_parcelados_da_carteira(card)
        if _rep:
            diag["parcelados_corrigidos"] = len(_rep)
    except Exception as ex:
        db.session.rollback()
        print(f"[pluggy] reparo de parcelados da carteira falhou: {ex}")
    if _carteira_casados:
        try:
            from app.carteira import avisar_pendentes
            avisar_pendentes(_carteira_casados)
        except Exception as ex:
            print(f"[pluggy] aviso da carteira falhou: {ex}")
    return (batch_id if qtde else None), qtde


def _atualizar_cartoes(api_key, item):
    """Cria vínculos para cartões que apareceram no item depois do cadastro."""
    from app import db
    from app.models import PluggyAccountLink
    for acc in list_credit_accounts(api_key, item.item_id):
        if PluggyAccountLink.query.filter_by(account_id=acc["id"]).first():
            continue
        numero = str(acc.get("number") or "")
        db.session.add(PluggyAccountLink(
            user_id=item.user_id,
            pluggy_item_id=item.id,
            account_id=acc["id"],
            account_name=(acc.get("marketingName") or acc.get("name") or "Cartão")[:160],
            number_last4=numero[-4:] if numero else None,
            sync_from=date.today() - timedelta(days=30),
        ))
    db.session.flush()


def sincronizar_usuario(user_id, relatorio=None):
    """Sincroniza todos os cartões vinculados do usuário. Retorna lista de resultados.

    Se `relatorio` (lista) for passado, recebe uma linha por cartão/erro para mostrar na tela.
    """
    if relatorio is None:
        relatorio = []
    from app import db
    from app.models import PluggyItem
    from app.notificar import notificar

    api_key = get_api_key()
    resultados = []
    try:
        from app.cartao_adicional import limpar_lancamentos_carteira
        _n_cad = limpar_lancamentos_carteira(user_id)
        if _n_cad:
            relatorio.append({"tipo": "info", "texto":
                f"{_n_cad} lançamento(s) do cartão adicional (Carteira/Ourocard) excluído(s) dos gastos."})
    except Exception as ex:
        db.session.rollback()
        print(f"[pluggy] limpeza do cartão adicional falhou: {ex}")
    for item in PluggyItem.query.filter_by(user_id=user_id).all():
        try:
            info = get_item(api_key, item.item_id)
            item.status = info.get("status")
            _atualizar_cartoes(api_key, item)
            db.session.refresh(item)
            for link in item.accounts:
                nome = f"{link.account_name}" + (f" ••{link.number_last4}" if link.number_last4 else "")
                if not link.card_id:
                    relatorio.append({"tipo": "aviso", "texto":
                        f"{nome}: não está vinculado a nenhum cartão do app — vincule na tela de Open Finance."})
                    continue
                diag = {}
                batch_id, qtde = sincronizar_link(api_key, link, diag)
                if diag:
                    relatorio.append({"tipo": "info", "texto": (
                        f"{nome} → {link.card.name}: desde {diag['desde']:%d/%m/%Y}, "
                        f"a Pluggy devolveu {diag['recebidas']} transação(ões); "
                        f"{diag['importadas']} importada(s), {diag['ja_importadas']} já importada(s), "
                        f"{diag['ja_lancadas']} já lançada(s) à mão/PDF, das importadas {diag['pendentes']} ainda pendente(s) no banco, "
                        f"{diag['pagamentos']} pagamento(s)/estorno(s)"
                        + (f", {diag['confirmadas_carteira']} lançada(s) pela Carteira do Google e agora confirmada(s)"
                           if diag.get('confirmadas_carteira') else "")
                        + (f", {diag['cartao_adicional']} do cartão adicional ignorada(s)"
                           if diag.get('cartao_adicional') else "")
                        + (f" ({diag['cartao_adicional_excluidos']} já lançada(s) foram excluída(s))"
                           if diag.get('cartao_adicional_excluidos') else "")
                        + (" — conta do cartão adicional, não sincronizada"
                           if diag.get('cartao_adicional_conta') else "") + ".")})
                if qtde:
                    resultados.append({"card": link.card, "batch_id": batch_id, "qtde": qtde})
                    mensagem = "Chegaram pelo Open Finance. Revise e aprove os lançamentos."
                    _ids_lote, _cats = [], ""
                    try:
                        from app.agente_andamento import gastos_do_lote
                        from app.models import Expense
                        _ids_lote = gastos_do_lote([batch_id])
                        _nomes = [x.description for x in
                                  (Expense.query.get(i) for i in _ids_lote) if x]
                        if _nomes:
                            _cats = ", ".join(_nomes[:3]) + ("…" if len(_nomes) > 3 else "")
                    except Exception as e:
                        print(f"[pluggy] categorias do lote falharam: {e}")
                    try:
                        from app.agente_andamento import andamento_com_lote, hoje_brasilia
                        andamento = andamento_com_lote(user_id, hoje_brasilia(), [batch_id],
                                                       primeiro=_ids_lote)
                        if andamento:
                            mensagem = f"Revise e aprove. Andamento:\n{andamento}"
                    except Exception as e:
                        print(f"[pluggy] andamento para o aviso falhou: {e}")
                    try:
                        from app.routes.dashboard import resumo_metas_partes
                        _rm = resumo_metas_partes(user_id, primeiro=_ids_lote)
                        if _rm:
                            mensagem += "\n\n🎯 Metas da parte do mês:\n" + _rm
                    except Exception as e:
                        print(f"[pluggy] resumo das metas falhou: {e}")
                    if _cats:
                        mensagem = f"🏷️ {_cats}\n" + mensagem
                    notificar(
                        user_id,
                        (f"💳 {_cats} · " if _cats else "💳 ")
                        + f"{qtde} compra(s) nova(s) em {link.card.name}",
                        mensagem,
                        link=f"/cartoes/{link.card_id}/lote/{batch_id}/revisao",
                        tag=f"openfinance-{link.card_id}",
                    )
            try:
                sincronizar_investimentos(api_key, item)
            except PluggyError as e:
                relatorio.append({"tipo": "aviso", "texto": f"{item.connector_name or 'Conexão'}: investimentos não vieram ({e})"})
            item.last_sync_at = datetime.utcnow()
            item.last_error = None
        except PluggyError as e:
            db.session.rollback()
            item.last_error = str(e)[:500]
            relatorio.append({"tipo": "erro", "texto": f"{item.connector_name or 'Conexão'}: {e}"})
            print(f"[pluggy] item {item.item_id}: {e}")
        db.session.commit()
    try:
        registrar_saldo_investimentos(user_id)
    except Exception as e:
        db.session.rollback()
        print(f"[pluggy] saldo de investimentos: {e}")
    return resultados


def rodar_sincronizacao_diaria(app):
    """Job do scheduler: uma execução por dia, mesmo com vários workers."""
    from sqlalchemy.exc import IntegrityError
    from app import db
    from app.models import AgenteExecucao, PluggyItem

    with app.app_context():
        if not configurado():
            return
        try:
            db.session.add(AgenteExecucao(job=JOB_NAME, run_date=date.today()))
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return
        user_ids = {i.user_id for i in PluggyItem.query.all()}
        for uid in user_ids:
            try:
                r = sincronizar_usuario(uid)
                print(f"[pluggy] usuário {uid}: {sum(x['qtde'] for x in r)} compra(s) importada(s)")
            except Exception as e:
                db.session.rollback()
                print(f"[pluggy] falha usuário {uid}: {e}")
