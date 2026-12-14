"""Menu Investimentos: posições que chegam pela Pluggy (Open Finance)."""
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app import db
from app import pluggy
from app.models import (InvestimentoCronogramaCfg, InvestimentoSaldoDia, InvestimentoUso,
                        PluggyInvestimento, PluggyItem)

investimentos_bp = Blueprint("investimentos", __name__)

TIPOS = {"FIXED_INCOME": "Renda fixa", "MUTUAL_FUND": "Fundos", "SECURITY": "Previdência e títulos",
         "EQUITY": "Ações", "ETF": "ETFs", "COE": "COE", "OTHER": "Outros"}
SUBTIPOS = {"CDB": "CDB", "LCI": "LCI", "LCA": "LCA", "LC": "LC", "CRI": "CRI", "CRA": "CRA",
            "TREASURY": "Tesouro Direto", "DEBENTURES": "Debêntures", "RETIREMENT": "Previdência",
            "PGBL": "PGBL", "VGBL": "VGBL", "POUPANCA": "Poupança", "SAVINGS": "Poupança",
            "STOCK": "Ações", "INVESTMENT_FUND": "Fundo", "MULTIMARKET_FUND": "Fundo multimercado",
            "FIXED_INCOME_FUND": "Fundo de renda fixa", "STOCK_FUND": "Fundo de ações",
            "REAL_ESTATE_FUND": "Fundo imobiliário", "ETF": "ETF", "BDR": "BDR"}


def _f(v):
    return float(v) if v is not None else None


def _valor(txt):
    """Converte '1.234,56', '1234.56' ou 'R$ 1.234' em Decimal (None se vazio/inválido)."""
    t = (txt or "").replace("R$", "").replace(" ", "").strip()
    if not t:
        return None
    if "," in t or re.fullmatch(r"-?\d{1,3}(\.\d{3})+", t):   # 1.234,56 ou 10.000 (milhar com ponto)
        t = t.replace(".", "").replace(",", ".")
    try:
        v = Decimal(t)
    except InvalidOperation:
        return None
    return v.quantize(Decimal("0.01"))


def _data(txt):
    try:
        return datetime.strptime((txt or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _cronograma(uid, total_pluggy):
    """Lançamentos em ordem de data com o saldo corrente: cada uso consome o valor executado (se já saiu)
    ou o planejado (se ainda vai sair); lançamentos a crédito somam ao saldo.
    Saldo atual = partida − saídas executadas + entradas recebidas."""
    cfg = InvestimentoCronogramaCfg.query.filter_by(user_id=uid).first()
    partida = _f(cfg.saldo_inicial) if cfg else total_pluggy
    # Já executado/recebido sai do planejado: entra no cronograma na data em que de fato
    # aconteceu (não na prevista), para o saldo corrente refletir o dinheiro que já entrou/saiu.
    usos = sorted(InvestimentoUso.query.filter_by(user_id=uid).all(),
                  key=lambda u: ((u.data_execucao or u.data) if u.executado else u.data, u.id))
    hoje = date.today()
    ref_partida = cfg.atualizado_em if cfg else None

    def _na_partida(u):
        """Executado antes da última atualização do saldo de partida: já está nele."""
        return bool(u.executado and ref_partida and (u.marcado_em is None or u.marcado_em <= ref_partida))

    linhas, corrente = [], partida
    exec_total = pend_total = entr_exec = entr_pend = 0.0
    for u in usos:
        plan = _f(u.valor_planejado) or 0
        real = (_f(u.valor_executado) if u.valor_executado is not None else plan) if u.executado else None
        cred = bool(u.credito)
        if _na_partida(u):
            linhas.append({"u": u, "plan": plan, "real": real, "saldo": None, "cred": cred,
                           "dif": real - plan, "atrasado": False, "na_partida": True})
            continue
        valor = real if u.executado else plan
        corrente += valor if cred else -valor
        if u.executado:
            if cred:
                entr_exec += real
            else:
                exec_total += real
        elif cred:
            entr_pend += plan
        else:
            pend_total += plan
        linhas.append({"u": u, "plan": plan, "real": real, "saldo": corrente, "cred": cred,
                       "dif": (real - plan) if u.executado else None,
                       "atrasado": (not u.executado) and u.data < hoje, "na_partida": False})
    saldo_atual = partida - exec_total + entr_exec
    final = saldo_atual - pend_total + entr_pend
    base = (partida + entr_exec + entr_pend) or 1
    if base <= 0:
        base = 1
    return {"definido": cfg is not None, "partida": partida, "linhas": linhas,
            "executado": exec_total, "pendente": pend_total, "entr_exec": entr_exec, "entr_pend": entr_pend, "saldo_atual": saldo_atual, "final": final,
            "pct_exec": max(0, min(100, exec_total / base * 100)),
            "pct_pend": max(0, min(100 - min(100, exec_total / base * 100), pend_total / base * 100)),
            "atrasados": sum(1 for l in linhas if l["atrasado"]),
            "prox": next((l for l in linhas if not l["u"].executado), None)}


@investimentos_bp.route("/")
@login_required
def index():
    uid = current_user.id
    conectado = PluggyItem.query.filter_by(user_id=uid).count() > 0
    todos = PluggyInvestimento.query.filter_by(user_id=uid).all()
    ativos = [p for p in todos if p.status != "TOTAL_WITHDRAWAL" and float(p.saldo or 0) > 0.005]
    resgatados = [p for p in todos if p not in ativos]
    total = sum(_f(p.saldo) or 0 for p in ativos)
    aplicado = sum(_f(p.aplicado) or 0 for p in ativos if p.aplicado is not None)
    rendimento = sum(_f(p.rendimento) or 0 for p in ativos if p.rendimento is not None)
    com_aplic = [p for p in ativos if p.aplicado is not None]
    pond = [(p.rent_12m, _f(p.saldo) or 0) for p in ativos if p.rent_12m is not None]
    rent_12m = (sum(r * w for r, w in pond) / sum(w for _, w in pond)) if pond and sum(w for _, w in pond) else None
    pond_m = [(p.rent_mes, _f(p.saldo) or 0) for p in ativos if p.rent_mes is not None]
    rent_mes = (sum(r * w for r, w in pond_m) / sum(w for _, w in pond_m)) if pond_m and sum(w for _, w in pond_m) else None

    por_tipo = {}
    for p in ativos:
        k = TIPOS.get(p.tipo or "OTHER", p.tipo or "Outros")
        por_tipo[k] = por_tipo.get(k, 0) + (_f(p.saldo) or 0)
    alocacao = sorted(({"nome": k, "valor": v, "pct": (v / total * 100 if total else 0)}
                       for k, v in por_tipo.items()), key=lambda x: -x["valor"])

    grupos = {}
    for p in sorted(ativos, key=lambda p: -(_f(p.saldo) or 0)):
        grupos.setdefault(p.instituicao or "Sem instituição", []).append(p)
    grupos = sorted(grupos.items(), key=lambda kv: -sum(_f(p.saldo) or 0 for p in kv[1]))

    hoje = date.today()
    vencimentos = sorted([p for p in ativos if p.vencimento and p.vencimento <= hoje + timedelta(days=365)],
                         key=lambda p: p.vencimento)
    hist = [{"d": r.data.isoformat(), "v": float(r.total)} for r in
            InvestimentoSaldoDia.query.filter_by(user_id=uid).order_by(InvestimentoSaldoDia.data).all()]
    ult = max((p.atualizado_em for p in todos if p.atualizado_em), default=None)
    conexoes = [{"nome": it.connector_name or "Conexão", "status": it.status, "sync": it.last_sync_at,
                 "n": sum(1 for p in ativos if p.pluggy_item_id == it.id), "erro": it.last_error}
                for it in PluggyItem.query.filter_by(user_id=uid).order_by(PluggyItem.created_at).all()]
    return render_template("investimentos/index.html", conectado=conectado, configurado=pluggy.configurado(),
                           total=total, aplicado=aplicado if com_aplic else None,
                           rendimento=rendimento if com_aplic else None, rent_12m=rent_12m, rent_mes=rent_mes,
                           alocacao=alocacao, grupos=grupos, vencimentos=vencimentos, resgatados=resgatados,
                           hist=hist, ultima=ult, conexoes=conexoes, tipos=TIPOS, subtipos=SUBTIPOS, hoje=hoje, n=len(ativos),
                           crono=_cronograma(uid, total))


@investimentos_bp.route("/atualizar", methods=["POST"])
@login_required
def atualizar():
    try:
        rel = pluggy.atualizar_investimentos_usuario(current_user.id)
        for r in rel:
            flash(r["texto"], "warning" if r["tipo"] == "erro" else "info")
    except pluggy.PluggyError as e:
        db.session.rollback()
        flash(f"Não consegui atualizar: {e}", "warning")
    return redirect(url_for("investimentos.index"))


# ── Cronograma de uso do dinheiro ─────────────────────────────────────────────
def _volta():
    return redirect(url_for("investimentos.index") + "#cronograma")


@investimentos_bp.route("/cronograma/saldo", methods=["POST"])
@login_required
def cronograma_saldo():
    uid = current_user.id
    if request.form.get("usar_total"):
        v = Decimal(str(sum(_f(p.saldo) or 0 for p in PluggyInvestimento.query.filter_by(user_id=uid).all()
                            if p.status != "TOTAL_WITHDRAWAL"))).quantize(Decimal("0.01"))
    else:
        v = _valor(request.form.get("saldo_inicial"))
    if v is None:
        flash("Informe um saldo de partida válido.", "warning")
        return _volta()
    cfg = InvestimentoCronogramaCfg.query.filter_by(user_id=uid).first()
    if not cfg:
        cfg = InvestimentoCronogramaCfg(user_id=uid)
        db.session.add(cfg)
    cfg.saldo_inicial = v
    cfg.atualizado_em = datetime.utcnow()   # o que já foi executado passa a contar como incluído
    db.session.commit()
    flash("Saldo de partida do cronograma atualizado.", "info")
    return _volta()


@investimentos_bp.route("/cronograma/novo", methods=["POST"])
@login_required
def cronograma_novo():
    d, desc, v = _data(request.form.get("data")), (request.form.get("descricao") or "").strip(), _valor(request.form.get("valor"))
    if not d or not desc or v is None or v <= 0:
        flash("Preencha data, descrição e um valor maior que zero (use o tipo Entrada para créditos).", "warning")
        return _volta()
    db.session.add(InvestimentoUso(user_id=current_user.id, data=d, descricao=desc[:200], valor_planejado=v,
                                   credito=request.form.get("tipo") == "credito",
                                   obs=(request.form.get("obs") or "").strip()[:300] or None))
    db.session.commit()
    return _volta()


def _meu(uso_id):
    return InvestimentoUso.query.filter_by(id=uso_id, user_id=current_user.id).first_or_404()


@investimentos_bp.route("/cronograma/<int:uso_id>/salvar", methods=["POST"])
@login_required
def cronograma_salvar(uso_id):
    u = _meu(uso_id)
    d, desc, v = _data(request.form.get("data")), (request.form.get("descricao") or "").strip(), _valor(request.form.get("valor"))
    if not d or not desc or v is None or v <= 0:
        flash("Data, descrição e valor planejado são obrigatórios.", "warning")
        return _volta()
    u.data, u.descricao, u.valor_planejado = d, desc[:200], v
    u.credito = request.form.get("tipo") == "credito"
    u.obs = (request.form.get("obs") or "").strip()[:300] or None
    era_executado = u.executado
    u.executado = bool(request.form.get("executado"))
    if u.executado and not era_executado:
        u.marcado_em = datetime.utcnow()
    elif not u.executado:
        u.marcado_em = None
    if u.executado:
        u.valor_executado = _valor(request.form.get("valor_executado"))
        u.data_execucao = _data(request.form.get("data_execucao")) or u.data_execucao or date.today()
    else:
        u.valor_executado, u.data_execucao = None, None
    db.session.commit()
    return _volta()


@investimentos_bp.route("/cronograma/<int:uso_id>/executar", methods=["POST"])
@login_required
def cronograma_executar(uso_id):
    u = _meu(uso_id)
    if u.executado:
        u.executado, u.valor_executado, u.data_execucao, u.marcado_em = False, None, None, None
    else:
        u.executado = True
        u.valor_executado = _valor(request.form.get("valor_executado"))
        u.data_execucao = date.today()
        u.marcado_em = datetime.utcnow()
    db.session.commit()
    return _volta()


@investimentos_bp.route("/cronograma/<int:uso_id>/excluir", methods=["POST"])
@login_required
def cronograma_excluir(uso_id):
    db.session.delete(_meu(uso_id))
    db.session.commit()
    return _volta()
