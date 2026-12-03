"""Menu Investimentos: posições que chegam pela Pluggy (Open Finance)."""
from datetime import date, timedelta

from flask import Blueprint, flash, redirect, render_template, url_for
from flask_login import current_user, login_required

from app import db
from app import pluggy
from app.models import InvestimentoSaldoDia, PluggyInvestimento, PluggyItem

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
                           hist=hist, ultima=ult, conexoes=conexoes, tipos=TIPOS, subtipos=SUBTIPOS, hoje=hoje, n=len(ativos))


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
