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

def _motivo_ignorar(tx):
    """None se for compra a importar; senão, o motivo de ignorar."""
    # Compras PENDING (fatura aberta no Open Finance) também são importadas;
    # a duplicidade quando viram POSTED é barrada pelo dedup (descrição, valor, data).
    valor = float(tx.get("amount") or 0)
    tipo = (tx.get("type") or "").upper()
    # Em conta de cartão na Pluggy: valor positivo = compra; negativo = pagamento/estorno.
    if valor > 0 or (valor < 0 and tipo == "DEBIT" and "PAGAMENTO" not in
                     (tx.get("description") or "").upper()):
        return None
    return "pagamento/estorno"


def _eh_compra(tx):
    return _motivo_ignorar(tx) is None


def _data(s):
    if not s:
        return None
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).date()


def _final_do_cartao(meta):
    """Últimos 4 dígitos do plástico que fez a compra (quando o banco informa)."""
    num = "".join(ch for ch in str(meta.get("cardNumber") or "") if ch.isdigit())
    return num[-4:] if len(num) >= 4 else None


def _cartoes_por_final(user_id, link):
    """final → Card do app, para separar compras de plásticos diferentes que o
    banco entrega numa mesma conta de cartão (ex.: Visa e Mastercard)."""
    from app.models import Card
    m = {}
    for c in Card.query.filter_by(user_id=user_id, is_active=True).all():
        if c.last_digits and len(c.last_digits) == 4:
            m.setdefault(c.last_digits, c)
    try:
        from app.carteira import mapa, obter_config
        cfg = obter_config(user_id, criar=False)
        if cfg:
            for final, cid in mapa(cfg).items():
                c = Card.query.filter_by(id=cid, user_id=user_id, is_active=True).first()
                if c:
                    m.setdefault(final, c)
    except Exception as ex:
        print(f"[pluggy] mapa de finais falhou: {ex}")
    # O próprio número da conta Pluggy aponta para o cartão vinculado
    if link.number_last4 and link.card:
        m[link.number_last4] = link.card
    return m


def sincronizar_link(api_key, link, diag=None):
    """Importa compras novas de um cartão vinculado. Retorna (batch_id, qtde).

    Se `diag` (dict) for passado, é preenchido com as contagens do que veio da Pluggy.
    Compras de outro plástico (final de cartão de outro Card do app) vão para
    aquele cartão; ficam em diag["outros"] = [(card, batch_id, qtde)].
    """
    if diag is None:
        diag = {}
    from collections import Counter
    from app import db
    from app.models import CardEntry
    from app.routes.cards import finalizar_lote
    from app.utils import get_billing_month, get_open_billing_month

    card = link.card
    if not card:
        return None, 0

    ate = date.today()
    desde = link.sync_from or (ate - timedelta(days=30))
    txs = list_transactions(api_key, link.account_id, desde, ate)
    diag.update(desde=desde, recebidas=len(txs), importadas=0, ja_importadas=0,
                pendentes=0, pagamentos=0, ja_lancadas=0, outros=[])
    finais_vistos = Counter()
    por_final = _cartoes_por_final(link.user_id, link)

    ids_atuais = {tx["id"] for tx in txs}
    # pluggy_tx_id de todos os cartões do usuário (o id é único na Pluggy)
    ids_existentes = {
        r[0] for r in db.session.query(CardEntry.pluggy_tx_id)
        .filter(CardEntry.user_id == link.user_id, CardEntry.pluggy_tx_id.isnot(None)).all()
    }

    suaves_cache, orfaos_cache = {}, {}

    def _suaves(c):
        # Dedup "suave" contra lançamentos manuais/PDF: (descrição, valor, data)
        if c.id not in suaves_cache:
            suaves_cache[c.id] = {
                (e.description[:40].upper().strip(), str(round(float(e.amount), 2)), e.entry_date)
                for e in CardEntry.query.filter(
                    CardEntry.card_id == c.id,
                    CardEntry.entry_date >= desde,
                    CardEntry.status != "excluido",
                ).all()
            }
        return suaves_cache[c.id]

    def _orfaos(c):
        # Lançamentos com id da Pluggy que não veio mais (compra PENDING que
        # virou POSTED com outro id). Só dentro do período consultado.
        if c.id not in orfaos_cache:
            orfaos_cache[c.id] = [
                e for e in CardEntry.query.filter(
                    CardEntry.card_id == c.id,
                    CardEntry.pluggy_tx_id.isnot(None),
                    CardEntry.status != "excluido",
                    CardEntry.entry_date >= desde,
                ).all() if e.pluggy_tx_id not in ids_atuais
            ]
        return orfaos_cache[c.id]

    lotes = {}   # card.id → [card, batch_id, qtde]
    _carteira_casados = []
    for tx in txs:
        finais_vistos[_final_do_cartao(tx.get("creditCardMetadata") or {}) or "?"] += 1
        if tx["id"] in ids_existentes:
            diag["ja_importadas"] += 1
            continue
        motivo = _motivo_ignorar(tx)
        if motivo:
            diag["pagamentos"] += 1
            continue
        meta = tx.get("creditCardMetadata") or {}
        final_tx = _final_do_cartao(meta)
        alvo = por_final.get(final_tx, card) if final_tx else card
        entry_date = _data(tx.get("date")) or ate
        valor = Decimal(str(abs(float(tx.get("amount") or 0)))).quantize(Decimal("0.01"))
        if valor <= 0:
            continue
        desc = (tx.get("description") or tx.get("descriptionRaw") or "Sem descrição").strip()[:160]
        _tp = int(meta.get("totalInstallments") or 1)
        _pn = int(meta.get("installmentNumber") or 1)

        # Mesma compra que já tinha entrado com outro id (PENDING → POSTED)
        orfaos = _orfaos(alvo)
        _o = next((e for e in sorted(orfaos, key=lambda e: abs((e.entry_date - entry_date).days))
                   if e.amount == valor and abs((e.entry_date - entry_date).days) <= 3
                   and (e.installment_no or 1) == _pn), None)
        if _o is not None:
            orfaos.remove(_o)
            _o.pluggy_tx_id = tx["id"]
            if (tx.get("status") or "").upper() != "PENDING" and _o.notes:
                _o.notes = _o.notes.replace(" (compra pendente na fatura)", "")
            ids_existentes.add(tx["id"])
            diag["reconfirmadas"] = diag.get("reconfirmadas", 0) + 1
            continue

        # Compra que já entrou pela notificação da Carteira do Google: só confirma
        if _pn == 1:
            from app.carteira import casar_com_pluggy as _ccp
            _casado = _ccp(alvo, valor, entry_date, tx["id"], _tp, _pn, desc=desc)
            if _casado:
                _carteira_casados.append(_casado)
                ids_existentes.add(tx["id"])
                diag["confirmadas_carteira"] = diag.get("confirmadas_carteira", 0) + 1
                continue
        if (desc[:40].upper(), str(round(float(valor), 2)), entry_date) in _suaves(alvo):
            diag["ja_lancadas"] += 1
            continue

        total_parc, parc_no = _tp, _pn
        # Parcela 2+ já foi lançada automaticamente a partir da 1ª — ignorar
        from app.utils import e_parcela_seguinte_importada as _epsi
        if _epsi(total_parc, parc_no):
            diag["parcelas_seguintes"] = diag.get("parcelas_seguintes", 0) + 1
            continue
        yr, mo = get_billing_month(entry_date, alvo.closing_day)
        from app.utils import ajustar_fatura_por_fechamento as _afpf
        _bm_calc = f"{yr}-{mo:02d}"
        _bm_aj = _afpf(link.user_id, entry_date, _bm_calc, permitir_recuar=True)
        # Recuo = a fatura anterior fechou depois da compra: fica nela mesmo fechada
        billing_month = (_bm_aj if _bm_aj < _bm_calc
                         else get_open_billing_month(link.user_id, _bm_aj))

        lote = lotes.setdefault(alvo.id, [alvo, "of" + uuid.uuid4().hex[:6], 0])
        db.session.add(CardEntry(
            card_id=alvo.id,
            user_id=link.user_id,
            description=desc,
            amount=valor,
            entry_date=entry_date,
            kind="parcelado" if total_parc > 1 else "pontual",
            installments=total_parc,
            installment_no=parc_no,
            category="A classificar",
            status="em_avaliacao",
            batch_id=lote[1],
            billing_month=billing_month,
            pluggy_tx_id=tx["id"],
            notes="Importado via Open Finance" + (
                " (compra pendente na fatura)" if (tx.get("status") or "").upper() == "PENDING" else ""),
        ))
        ids_existentes.add(tx["id"])
        _suaves(alvo).add((desc[:40].upper(), str(round(float(valor), 2)), entry_date))
        if (tx.get("status") or "").upper() == "PENDING":
            diag["pendentes"] += 1
        lote[2] += 1

    diag["finais"] = dict(finais_vistos)
    diag["importadas"] = sum(l[2] for l in lotes.values())
    db.session.flush()
    for alvo, batch_id, n in lotes.values():
        finalizar_lote(alvo.id, batch_id, link.user_id)  # parcelas planejadas + regras
    db.session.commit()
    if _carteira_casados:
        try:
            from app.carteira import avisar_pendentes
            avisar_pendentes(_carteira_casados)
        except Exception as ex:
            print(f"[pluggy] aviso da carteira falhou: {ex}")
    principal = lotes.get(card.id)
    diag["outros"] = [tuple(l) for cid, l in lotes.items() if cid != card.id]
    return (principal[1], principal[2]) if principal else (None, 0)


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


def _avisar_lote(user_id, card, batch_id, qtde):
    """Push das compras novas que chegaram pelo Open Finance num cartão."""
    from app.notificar import notificar
    mensagem = "Chegaram pelo Open Finance. Revise e aprove os lançamentos."
    _ids_lote, _cats = [], ""
    try:
        from app.agente_andamento import gastos_do_lote
        from app.models import Expense
        _ids_lote = gastos_do_lote([batch_id])
        _nomes = [x.description for x in (Expense.query.get(i) for i in _ids_lote) if x]
        if _nomes:
            _cats = ", ".join(_nomes[:3]) + ("…" if len(_nomes) > 3 else "")
    except Exception as e:
        print(f"[pluggy] categorias do lote falharam: {e}")
    try:
        from app.agente_andamento import andamento_com_lote, hoje_brasilia
        andamento = andamento_com_lote(user_id, hoje_brasilia(), [batch_id], primeiro=_ids_lote)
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
        (f"💳 {_cats} · " if _cats else "💳 ") + f"{qtde} compra(s) nova(s) em {card.name}",
        mensagem,
        link=f"/cartoes/{card.id}/lote/{batch_id}/revisao",
        tag=f"openfinance-{card.id}",
    )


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
    for item in PluggyItem.query.filter_by(user_id=user_id).all():
        try:
            info = get_item(api_key, item.item_id)
            item.status = info.get("status")
            _atualizar_cartoes(api_key, item)
            db.session.refresh(item)
            print(f"[pluggy] usuário {user_id} conexão {item.connector_name} status={item.status} "
                  f"execução={info.get('executionStatus')} atualizada={info.get('lastUpdatedAt')} "
                  f"contas={[(l.account_name, l.number_last4, l.card.name if l.card else None) for l in item.accounts]}")
            for link in item.accounts:
                nome = f"{link.account_name}" + (f" ••{link.number_last4}" if link.number_last4 else "")
                if not link.card_id:
                    relatorio.append({"tipo": "aviso", "texto":
                        f"{nome}: não está vinculado a nenhum cartão do app — vincule na tela de Open Finance."})
                    continue
                diag = {}
                batch_id, qtde = sincronizar_link(api_key, link, diag)
                if diag:
                    finais = ", ".join(f"••{k}: {v}" for k, v in sorted(diag.get("finais", {}).items()))
                    relatorio.append({"tipo": "info", "texto": (
                        f"{nome} → {link.card.name}: desde {diag['desde']:%d/%m/%Y}, "
                        f"a Pluggy devolveu {diag['recebidas']} transação(ões); "
                        f"{diag['importadas']} importada(s), {diag['ja_importadas']} já importada(s), "
                        f"{diag['ja_lancadas']} já lançada(s) à mão/PDF, das importadas {diag['pendentes']} ainda pendente(s) no banco, "
                        f"{diag['pagamentos']} pagamento(s)/estorno(s)"
                        + (f", {diag['confirmadas_carteira']} lançada(s) pela Carteira do Google e agora confirmada(s)"
                           if diag.get('confirmadas_carteira') else "")
                        + (f", {diag['reconfirmadas']} já lançada(s) que mudaram de id no banco (pendente → fechada)"
                           if diag.get('reconfirmadas') else "")
                        + "".join(f", {n} enviada(s) para {c.name} pelo final do cartão"
                                  for c, _b, n in diag.get("outros", []))
                        + (f". Transações por final do plástico: {finais}" if finais else "")
                        + ".")})
                lotes = ([(link.card, batch_id, qtde)] if qtde else []) + list(diag.get("outros", []))
                for c_lote, b_lote, n_lote in lotes:
                    resultados.append({"card": c_lote, "batch_id": b_lote, "qtde": n_lote})
                    _avisar_lote(user_id, c_lote, b_lote, n_lote)
            item.last_sync_at = datetime.utcnow()
            item.last_error = None
        except PluggyError as e:
            db.session.rollback()
            item.last_error = str(e)[:500]
            relatorio.append({"tipo": "erro", "texto": f"{item.connector_name or 'Conexão'}: {e}"})
            print(f"[pluggy] item {item.item_id}: {e}")
        db.session.commit()
    for linha in relatorio:
        print(f"[pluggy] usuário {user_id} {linha['tipo']}: {linha['texto']}")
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
