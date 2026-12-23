from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, abort
from flask_login import login_required, current_user
from sqlalchemy import or_
from app import db
from app.models import (Income, Expense, ExpenseShare, Project,
                        ProjectMember, User, HouseholdExpense, CardEntry)
from app.utils import get_user_monthly_summary, get_credits_debits, get_yearly_cashflow, get_user_balance_with

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/dashboard")
@login_required
def index():
    today = date.today()
    # Filtro de mês: se ?mes= fornecido (navegação manual), respeitar sempre.
    # Sem parâmetro: usar primeiro mês aberto.
    from app.utils import get_open_billing_month as _gobm_dash
    _mes_param = request.args.get("mes")
    if _mes_param:
        mes_filter = _mes_param   # usuário escolheu — respeitar mesmo fechado
    else:
        mes_filter = _gobm_dash(current_user.id, today.strftime("%Y-%m"))
    try:
        filter_year  = int(mes_filter[:4])
        filter_month = int(mes_filter[5:7])
    except Exception:
        filter_year  = today.year
        filter_month = today.month
    mes_filter = f"{filter_year}-{filter_month:02d}"
    # Prev/next para navegação
    _prev_mo = filter_month - 1 if filter_month > 1 else 12
    _prev_yr = filter_year if filter_month > 1 else filter_year - 1
    _next_mo = filter_month + 1 if filter_month < 12 else 1
    _next_yr = filter_year if filter_month < 12 else filter_year + 1
    prev_mes = f"{_prev_yr}-{_prev_mo:02d}"
    next_mes = f"{_next_yr}-{_next_mo:02d}"
    import calendar as _cal
    mes_nome = _cal.month_name[filter_month]

    summary = get_user_monthly_summary(current_user.id, filter_year, filter_month)

    # Dados do fluxo de caixa para os cards do dashboard
    cf_months = get_yearly_cashflow(current_user.id, filter_year)
    # Janeiro do ano seguinte (mesma regra da página Fluxo de Caixa)
    try:
        _jan_next = get_yearly_cashflow(current_user.id, filter_year + 1)
    except Exception:
        _jan_next = []
    if _jan_next:
        _jan = dict(_jan_next[0])
        _jan["is_next_year"] = True
        _jan["cumulative"] = (cf_months[-1]["cumulative"] if cf_months else 0.0) + _jan["net"]
        cf_months = cf_months + [_jan]
    # Saldo do mês = Saldo Proj. do Relatório (mesma regra do Fluxo de Caixa)
    from app.utils import aplicar_saldo_projetado
    aplicar_saldo_projetado(current_user.id,
                            [(filter_year + 1 if m.get("is_next_year") else filter_year, m)
                             for m in cf_months])
    cf_current = next(
        (m for m in cf_months if m["month"] == filter_month and not m.get("is_next_year")),
        cf_months[0] if cf_months else {}
    )
    _m12 = cf_months[:12]
    cf_totals = {
        "income":           sum(m["income"] for m in _m12),
        "income_recurring": sum(m["income_recurring"] for m in _m12),
        "income_eventual":  sum(m["income_eventual"] for m in _m12),
        "fixed":            sum(m["fixed_expense"] for m in _m12),
        "eventual":         sum(m["eventual_expense"] for m in _m12),
        "net":              sum(m["net"] for m in _m12),
    }
    cf_totals["total_expense"] = cf_totals["fixed"] + cf_totals["eventual"]
    cf_dec = next((m for m in cf_months if m["month"] == 12 and not m.get("is_next_year")),
                  cf_months[-1] if cf_months else {})
    # Usar filter_year/filter_month para calcular saldos entre membros
    from app.utils import get_user_balance_with as _gubw
    from app.models import User as _User
    _others = _User.query.filter(_User.id != current_user.id).all()
    credits_debits = []
    for _o in _others:
        _bal = _gubw(current_user.id, _o.id, filter_year, filter_month)
        if abs(_bal) > 0.005:
            credits_debits.append({"user": _o, "balance": _bal})

    # Projetos do usuário
    member_project_ids = [m.project_id for m in
                          ProjectMember.query.filter_by(user_id=current_user.id).all()]
    projects = Project.query.filter(
        (Project.owner_id == current_user.id) | (Project.id.in_(member_project_ids))
    ).order_by(Project.is_completed, Project.created_at.desc()).all()

    # Últimos gastos
    recent_expenses = []

    # Últimas rendas
    recent_incomes = []

    # Detalhes de gastos entre membros
    credits_debits_detail = []
    for cd in credits_debits:
        other = cd["user"]
        eu_paguei = db.session.query(Expense, ExpenseShare)\
            .join(ExpenseShare, ExpenseShare.expense_id == Expense.id)\
            .filter(Expense.payer_id == current_user.id,
                    ExpenseShare.user_id == other.id).all()
        outro_pagou = db.session.query(Expense, ExpenseShare)\
            .join(ExpenseShare, ExpenseShare.expense_id == Expense.id)\
            .filter(Expense.payer_id == other.id,
                    ExpenseShare.user_id == current_user.id).all()
        entries = []
        from datetime import date as _d
        def _parc(exp):
            if exp.kind != "recorrente" or not exp.recurrence_months:
                return ""
            md = (filter_year - exp.spent_at.year) * 12 + (filter_month - exp.spent_at.month) + 1
            md = max(1, min(md, exp.recurrence_months))
            return f"{md}/{exp.recurrence_months}"

        for exp, share in eu_paguei:
            if not exp.is_active_on(filter_year, filter_month):
                continue
            entries.append({
                "description": exp.description,
                "date": exp.spent_at,
                "amount": float(share.share_amount),
                "direction": "receber",
                "category": exp.category,
                "kind": exp.kind,
                "recurrence_months": exp.recurrence_months,
                "parcela": _parc(exp),
            })
        for exp, share in outro_pagou:
            if not exp.is_active_on(filter_year, filter_month):
                continue
            entries.append({
                "description": exp.description,
                "date": exp.spent_at,
                "amount": float(share.share_amount),
                "direction": "pagar",
                "category": exp.category,
                "kind": exp.kind,
                "recurrence_months": exp.recurrence_months,
                "parcela": _parc(exp),
            })
        entries.sort(key=lambda x: x["date"], reverse=True)
        credits_debits_detail.append({
            "user": other,
            "balance": get_user_balance_with(current_user.id, cd["user"].id, filter_year, filter_month),
            "entries": entries,
        })

    # Gastos da Casa
    household_links = HouseholdExpense.query.filter(
        or_(
            HouseholdExpense.owner_id == current_user.id,
            HouseholdExpense.shared_with_id == current_user.id
        )
    ).all()
    # Filtra: se shared_with_id for None, só o owner vê; se preenchido, ambos veem
    household_links = sorted(
        [hh for hh in household_links
         if (hh.owner_id == current_user.id or hh.shared_with_id == current_user.id)
         and (getattr(hh, "show_on_dashboard", True) is not False)],
        key=lambda h: h.display_order or 0
    )

    # Percentual desejável — ciclo real da fatura (1ª compra da fatura →
    # 1ª compra da fatura seguinte; reserva: dia 16 → dia 16)
    from app.agente_andamento import ciclo_fatura as _ciclo_fat, pct_ideal_ciclo as _pct_ciclo
    cycle_start, cycle_end = _ciclo_fat(current_user.id, mes_filter, today)
    desired_pct = _pct_ciclo(today, (cycle_start, cycle_end))

    household_expenses = []
    household_total_planned = 0.0
    household_total_spent = 0.0

    for hh in household_links:
        exp = hh.expense
        if not exp:
            continue
        # Gastos fixados no dashboard: sempre exibir, independente do período
        # (is_active_on é relevante só para recorrentes no fluxo normal)

        # Apenas entries explicitamente vinculados a este gasto via expense_id
        # Garante que os lançamentos batem exatamente com o que aparece no detalhe do cartão
        entries_card = CardEntry.query.filter(
            CardEntry.expense_id == exp.id,
            CardEntry.billing_month == mes_filter,
            CardEntry.status == "ativo",   # igual ao detalhe do cartão
        ).order_by(CardEntry.entry_date.desc()).all()

        spent_this_month = sum(float(e.amount) for e in entries_card)

        planned = float(exp.amount)
        pct = min(round(spent_this_month / planned * 100, 1) if planned > 0 else 0, 100)

        # Excedente atual: gasto efetuado vs esperado até agora (planejado * desired_pct)
        esperado_ate_hoje = round(planned * desired_pct / 100, 2)
        excedente_atual = round(spent_this_month - esperado_ate_hoje, 2)

        # Gasto por dia disponível: (planejado - gasto) / dias até dia 16
        dias_ate_fechamento = max((cycle_end - today).days, 0)
        saldo_disponivel = round(planned - spent_this_month, 2)
        gasto_dia_disponivel = round(saldo_disponivel / dias_ate_fechamento, 2) if dias_ate_fechamento > 0 else 0.0

        household_expenses.append({
            "expense": exp,
            "household": hh,
            "spent": spent_this_month,
            "pct": pct,
            "excedente_atual": excedente_atual,
            "esperado_ate_hoje": esperado_ate_hoje,
            "gasto_dia_disponivel": gasto_dia_disponivel,
            "dias_ate_fechamento": dias_ate_fechamento,
            "entries": entries_card,   # lançamentos individuais com cartão
        })
        household_total_planned += planned
        household_total_spent += spent_this_month

    household_pct = min(
        round(household_total_spent / household_total_planned * 100, 1)
        if household_total_planned > 0 else 0, 100
    )

    try:
        # ?ciclo=-1 → ciclo anterior (histórico das metas por parte)
        try:
            _ciclo_off = min(0, max(-24, int(request.args.get("ciclo", "0") or 0)))
        except ValueError:
            _ciclo_off = 0
        _evo_dash = _dados_evolucao(current_user.id, ciclo_off=_ciclo_off)
        _evo_dash["hoje_evo"] = _evo_dash.pop("_hoje_evo", None)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Falha ao montar evolução diária no painel")
        db.session.rollback()
        _evo_dash = dict(dias_evo=[], evolucao=[], ideal_dia={}, balanco=None,
                         tolerancia=5, evo_erro=True, opcoes_partes={},
                         hoje_evo=None, ciclo_nav=None)

    return render_template(
        "dashboard.html",
        **_evo_dash,
        summary=summary,
        cf_current=cf_current,
        cf_months=cf_months,
        cf_totals=cf_totals,
        cf_dec=cf_dec,
        credits_debits=credits_debits_detail,
        projects=projects[:4],
        all_projects_count=len(projects),
        recent_expenses=recent_expenses,
        recent_incomes=recent_incomes,
        household_expenses=household_expenses,
        household_total_planned=household_total_planned,
        household_total_spent=household_total_spent,
        household_pct=household_pct,
        desired_pct=desired_pct,
        today=today,
        mes_filter=mes_filter,
        filter_year=filter_year,
        filter_month=filter_month,
        mes_nome=mes_nome,
        prev_mes=prev_mes,
        next_mes=next_mes,
        mes_atual=today.strftime("%B/%Y").capitalize(),
    )


# Ordem fixa das "Metas por parte do mês" (painel e notificações)
ORDEM_METAS = ["cartao avulso", "mercado", "restaurante", "gasolina"]


def _norm_meta(s):
    import unicodedata
    return unicodedata.normalize("NFKD", (s or "").lower()).encode("ascii", "ignore").decode().strip()


def ordem_meta(desc):
    """Posição da meta na ordem preferida; as demais vêm depois, na ordem original."""
    d = _norm_meta(desc)
    for i, nome in enumerate(ORDEM_METAS):
        if d == nome or d.startswith(nome):
            return i
    for i, nome in enumerate(ORDEM_METAS):
        if nome in d:
            return i
    return len(ORDEM_METAS)


def resumo_metas_partes(user_id, primeiro=()):
    """Texto curto das metas por parte do mês (parte atual de cada gasto), na ordem
    preferida — usado no corpo das notificações de compra. Os gastos em
    `primeiro` (onde a compra foi enquadrada) vêm na frente. Inclui os gastos
    compartilhados e sempre os da ordem fixa (ex.: Cartão Avulso), mesmo sem
    metas por parte configuradas."""
    def _r(v):
        return ("R$ " + f"{v:,.2f}").replace(",", "X").replace(".", ",").replace("X", ".")
    try:
        dados = _dados_evolucao(user_id, somente_dono=False)
    except Exception as e:
        print(f"[metas] resumo falhou: {e}")
        return ""
    grupos = [g for g in (dados.get("evolucao") or [])
              if g.get("partes") or ordem_meta(g["desc"]) < len(ORDEM_METAS)]
    grupos.sort(key=lambda g: ordem_meta(g["desc"]))
    from app.agente_andamento import priorizar
    grupos = priorizar(grupos, primeiro)
    linhas = []
    for g in grupos:
        atual = next((p for p in g["partes"] if p.get("atual")), None)
        if atual:
            resta = atual["disponivel"] - atual["gasto"]
            sinal = (f"resta {_r(resta)}" if resta >= -0.004 else f"⚠ {_r(-resta)} acima")
            linhas.append(f"{'🔴' if atual['estourou'] else '🟢'} {g['desc']} · parte {atual['n']} "
                          f"({atual['label']}): {_r(atual['gasto'])} de {_r(atual['disponivel'])} · {sinal}")
        else:
            if g["partes"]:
                linhas.append(f"• {g['desc']}: {_r(sum(p['gasto'] for p in g['partes']))} de {_r(g['meta_total'])}")
            else:
                resta = g["planned"] - g["spent"]
                sinal = (f"resta {_r(resta)}" if resta >= -0.004 else f"⚠ {_r(-resta)} acima")
                linhas.append(f"{'🟢' if g['ok'] else '🔴'} {g['desc']} · mês: "
                              f"{_r(g['spent'])} de {_r(g['planned'])} · {sinal}")
    return "\n".join(linhas)


def _dados_evolucao(user_id, ciclo_off=0, somente_dono=True):
    """Evolução diária do Andamento (coluna de hoje, calculada na hora) +
    balanço atual. Usado no Painel inicial e na página de Avisos."""
    from app.agente_andamento import TOLERANCIA_PP
    # Evolução diária de cada gasto do Andamento (últimas 10 fotos)
    # + balanço ATUAL (calculado agora, com os lançamentos de hoje)
    from app.models import AndamentoDiario, PushInscricao
    from app.agente_andamento import (calcular_andamento, hoje_brasilia,
                                      mes_fatura_atual, mes_add, ciclo_fatura,
                                      primeira_compra_lancamento)
    from datetime import timedelta as _td_evo
    _hoje_real = hoje_brasilia()
    _hoje_evo = _hoje_real
    _historico = ciclo_off < 0
    # Fatura em curso conferida pelos lançamentos; ciclos anteriores = faturas anteriores
    mes_evo = mes_add(mes_fatura_atual(user_id, _hoje_real), ciclo_off)
    if _historico:
        # Ciclo encerrado: "hoje" = último dia do ciclo real daquela fatura
        _cs_h, _ce_h = ciclo_fatura(user_id, mes_evo)
        _hoje_evo = _ce_h - _td_evo(days=1)
        _cs, _ce = _cs_h, _ce_h
    else:
        _cs, _ce = ciclo_fatura(user_id, mes_evo, _hoje_evo)
    _ciclo_atual = (_cs, _ce)
    # Lançamento que definiu o início do ciclo (exibido no cabeçalho das metas)
    _pc = primeira_compra_lancamento(user_id, mes_evo)
    primeira_compra = (dict(
        data=_pc.entry_date, desc=_pc.description,
        cartao=_pc.card.name if getattr(_pc, "card", None) else "—",
        valor=float(_pc.amount)) if _pc else None)
    agora, pct_ideal_agora = calcular_andamento(user_id, mes_evo, _hoje_evo,
                                                somente_dono=somente_dono)

    # Só a coluna de HOJE, sempre calculada agora com os lançamentos atuais
    # (as fotos das noites anteriores continuam gravadas, mas não são exibidas).
    dias_evo = []
    por_gasto, ideal_dia = {}, {}
    from types import SimpleNamespace as _NS
    dias_evo.append(_hoje_evo)
    ideal_dia[_hoje_evo] = pct_ideal_agora
    for it in agora:
        por_gasto.setdefault(it["expense_id"], {})[_hoje_evo] = _NS(
            pct=it["pct"], pct_ideal=pct_ideal_agora, spent=it["spent"],
            planned=it["planned"])

    # Gasto por dia: dias já corridos do ciclo (contando hoje) e dias que
    # faltam até o fechamento (contando hoje) — ciclo real da fatura.
    dias_corridos = max((_hoje_evo - _cs).days + 1, 1)
    dias_restantes = max((_ce - _hoje_evo).days, 1)

    def _por_dia(planned, spent):
        saldo = planned - spent
        return dict(
            media_dia=round(spent / dias_corridos, 2),
            permitido_dia=round(max(saldo, 0) / dias_restantes, 2),
        )

    # Metas por parte do ciclo (configuradas por gasto)
    from app.models import MetaParte
    from app.agente_andamento import (partes_do_ciclo, gasto_por_parte,
                                      redistribuir_metas, indice_parte)
    _metas_cfg = {m.expense_id: m for m in MetaParte.query.filter_by(user_id=user_id).all()}
    # Datas de cada divisão possível (1 a 5), para o editor
    opcoes_partes = {n: [f"{a.strftime('%d/%m')}–{b.strftime('%d/%m')}"
                         for a, b in partes_do_ciclo(_hoje_evo, n, _ciclo_atual)] for n in range(1, 6)}

    evolucao = []
    for it in agora:
        porDia = por_gasto.get(it["expense_id"], {})
        projetado = round(it["planned"] * pct_ideal_agora / 100, 2)
        # Lançamentos de cartão vinculados a este gasto na fatura atual
        # (mesmo filtro usado no cálculo do Andamento)
        _lancs = (CardEntry.query
                  .filter(CardEntry.expense_id == it["expense_id"],
                          CardEntry.billing_month == mes_evo,
                          CardEntry.status == "ativo")
                  .order_by(CardEntry.entry_date.desc(), CardEntry.id.desc()).all())
        _subs = {}
        for _e in _lancs:
            _n = _e.subcategoria.nome if _e.subcategoria_id and _e.subcategoria else None
            _subs[_n] = _subs.get(_n, 0.0) + float(_e.amount)
        _tem_sub = any(k is not None for k in _subs)

        # Quadro por subcategoria (expandido): todas as subcategorias do gasto,
        # mesmo sem compra no ciclo, com orçado, gasto e saldo de cada uma.
        _exp_evo = Expense.query.get(it["expense_id"])
        _defs = list(getattr(_exp_evo, "subcategorias", None) or [])
        _subs_det = []
        if _defs or _tem_sub:
            _acc = {}
            for _e in _lancs:
                _k = _e.subcategoria_id or 0
                _g, _q = _acc.get(_k, (0.0, 0))
                _acc[_k] = (_g + float(_e.amount), _q + 1)
            _vistos = set()
            for _sd in _defs:
                _g, _q = _acc.get(_sd.id, (0.0, 0))
                _orc = float(_sd.valor) if _sd.valor is not None else None
                _subs_det.append({"id": _sd.id, "nome": _sd.nome, "gasto": round(_g, 2),
                                  "n": _q, "orcado": _orc,
                                  "saldo": round(_orc - _g, 2) if _orc is not None else None})
                _vistos.add(_sd.id)
            for _e in _lancs:   # subcategoria usada que não é deste gasto (raro)
                _k = _e.subcategoria_id
                if _k and _k not in _vistos and _e.subcategoria:
                    _g, _q = _acc[_k]
                    _subs_det.append({"id": _k, "nome": _e.subcategoria.nome, "gasto": round(_g, 2),
                                      "n": _q, "orcado": None, "saldo": None})
                    _vistos.add(_k)
            _subs_det.sort(key=lambda s: (-s["gasto"], s["nome"].lower()))
            _g0, _q0 = _acc.get(0, (0.0, 0))
            if _q0 or _defs:
                _subs_det.append({"id": 0, "nome": "Sem subcategoria", "gasto": round(_g0, 2),
                                  "n": _q0, "orcado": None, "saldo": None})

        def _ordenar_subs(d):
            # Maior valor primeiro; "sem subcategoria" sempre por último
            return [(k, round(v, 2)) for k, v in
                    sorted(d.items(), key=lambda kv: (kv[0] is None, -kv[1]))]

        def _lanc_dict(e):
            return {
                "data": e.entry_date,
                "desc": e.description,
                "cartao": e.card.name if getattr(e, "card", None) else "—",
                "parcela": (f"{e.installment_no}/{e.installments}"
                            if (e.installments or 1) > 1 else ""),
                "valor": float(e.amount),
                "sub": (e.subcategoria.nome
                        if e.subcategoria_id and e.subcategoria else None),
                "sub_id": e.subcategoria_id or 0,
                "id": e.id,
            }
        _partes = []
        _cfg = _metas_cfg.get(it["expense_id"])
        if _cfg:
            _intervalos = partes_do_ciclo(_hoje_evo, _cfg.n_partes, _ciclo_atual)
            _gastos_p = gasto_por_parte([(e.entry_date, e.amount) for e in _lancs], _intervalos)
            _metas_orig = _cfg.lista_metas()[:len(_intervalos)]
            # Disponível rolante: sobras/estouros redistribuídos mantendo a meta total
            _disp = redistribuir_metas(_metas_orig, _gastos_p, _intervalos, _hoje_evo)
            # Compras de cada parte (mesma regra de datas do gasto_por_parte)
            _compras_p = [[] for _ in _intervalos]
            for _e in _lancs:
                _compras_p[indice_parte(_e.entry_date, _intervalos)].append(_e)
            for _i, ((_a, _b), _meta, _g, _d) in enumerate(zip(_intervalos, _metas_orig, _gastos_p, _disp)):
                _dv = max(_d, 0.0)
                _subs_p = {}
                for _e in _compras_p[_i]:
                    _n = _e.subcategoria.nome if _e.subcategoria_id and _e.subcategoria else None
                    _subs_p[_n] = _subs_p.get(_n, 0.0) + float(_e.amount)
                _partes.append({
                    "compras": [_lanc_dict(_e) for _e in _compras_p[_i]],
                    "subs": _ordenar_subs(_subs_p) if _tem_sub else [],
                    "n": _i + 1, "inicio": _a, "fim": _b,
                    "label": f"{_a.strftime('%d/%m')}–{_b.strftime('%d/%m')}",
                    "meta": round(_meta, 2),            # meta original (configurada)
                    "disponivel": round(_dv, 2),        # meta ajustada pelo andamento
                    "ajuste": round(_d - _meta, 2),     # + sobra herdada / − estouro herdado
                    "negativo": _d < -0.004,            # meta total já estourada
                    "gasto": _g,
                    "pct": round(_g / _dv * 100, 1) if _dv > 0 else (100.0 if _g > 0 else 0.0),
                    "estourou": _g > _dv + 0.004,
                    "encerrada": _historico or _b < _hoje_evo,
                    "atual": (not _historico) and _a <= _hoje_evo <= _b,
                    "futura": (not _historico) and _hoje_evo < _a,
                })
        evolucao.append({
            "expense_id": it["expense_id"],
            "ordem_meta": ordem_meta(it["desc"]),
            "partes": _partes,
            "meta_total": round(sum(p["meta"] for p in _partes), 2),
            "restante_metas": round(sum(p["meta"] for p in _partes) - sum(p["gasto"] for p in _partes), 2),
            # Subtotais por subcategoria (só quando alguma foi usada)
            "subs": _ordenar_subs(_subs) if _tem_sub else [],
            "subs_det": _subs_det,
            # Opções para enquadrar cada lançamento numa subcategoria (select)
            "subs_opcoes": [(_sd.id, _sd.nome) for _sd in _defs],
            "lancamentos": [_lanc_dict(e) for e in _lancs],
            "desc": it["desc"],
            "planned": it["planned"], "spent": it["spent"], "pct": it["pct"],
            "ok": it["ok"],
            "projetado": projetado,
            "saldo": round(it["planned"] - it["spent"], 2),
            "dias": [porDia.get(d) for d in dias_evo],
            **_por_dia(it["planned"], it["spent"]),
        })
    evolucao.sort(key=lambda x: x["pct"] or 0, reverse=True)

    _tp = sum(g["planned"] for g in evolucao)
    _tg = sum(g["spent"] for g in evolucao)
    _tj = sum(g["projetado"] for g in evolucao)
    balanco = {
        "planejado": round(_tp, 2),
        "gasto": round(_tg, 2),
        "saldo": round(_tp - _tg, 2),
        "projetado": round(_tj, 2),
        "vs_projetado": round(_tj - _tg, 2),   # >0 = abaixo do esperado (folga)
        "pct": round(_tg / _tp * 100, 1) if _tp > 0 else 0,
        "pct_ideal": pct_ideal_agora,
        "mes": mes_evo,
        **_por_dia(_tp, _tg),
        "dias_corridos": dias_corridos,
        "dias_restantes": dias_restantes,
        "fim_ciclo": _ce,
    }
    return dict(dias_evo=dias_evo, evolucao=evolucao, ideal_dia=ideal_dia,
                balanco=balanco, tolerancia=TOLERANCIA_PP,
                opcoes_partes=opcoes_partes,
                _hoje_evo=_hoje_evo,
                ciclo_nav=dict(
                    off=ciclo_off, historico=_historico,
                    inicio=_cs, fim=_ce - _td_evo(days=1), mes=mes_evo,
                    anterior=ciclo_off - 1,
                    primeira=primeira_compra,
                    proximo=(ciclo_off + 1) if ciclo_off < 0 else None,
                ))


@dashboard_bp.route("/relatorio")
@login_required
def relatorio_membros():
    """Relatório financeiro completo — imprimível como PDF."""
    from app.utils import get_open_billing_month as _gobm_rel
    from app.models import User as _User, CardEntry, Income as _Inc
    from datetime import date as _dt
    import calendar as _cal2

    today = _dt.today()
    _mes_param = request.args.get("mes")
    if _mes_param:
        _mes = _mes_param
    else:
        _mes = _gobm_rel(current_user.id, today.strftime("%Y-%m"))
    try:
        filter_year  = int(_mes[:4])
        filter_month = int(_mes[5:7])
    except Exception:
        filter_year, filter_month = today.year, today.month

    MESES_PT = ["Janeiro","Fevereiro","Março","Abril","Maio","Junho",
                "Julho","Agosto","Setembro","Outubro","Novembro","Dezembro"]
    mes_label = f"{MESES_PT[filter_month-1]}/{filter_year}"

    # Navegação prev/next
    _prev_mo = filter_month - 1 if filter_month > 1 else 12
    _prev_yr = filter_year if filter_month > 1 else filter_year - 1
    _next_mo = filter_month + 1 if filter_month < 12 else 1
    _next_yr = filter_year if filter_month < 12 else filter_year + 1
    prev_mes = f"{_prev_yr}-{_prev_mo:02d}"
    next_mes = f"{_next_yr}-{_next_mo:02d}"

    # ── 0. Parcelados: MESMA fonte de dados do menu /parcelados ────────────
    # Reaproveita exatamente a query + sincronização do menu Parcelados,
    # pra garantir que o relatório NUNCA divirja do que aparece lá.
    from collections import defaultdict
    from app.utils import parcelados_projetados, planejado_cartao_parcelado
    _pis_all = parcelados_projetados(current_user.id)

    por_mes_pi = defaultdict(list)
    for _p in _pis_all:
        por_mes_pi[_p.billing_month].append(_p)

    # ── 1. Renda fixa do mês ──────────────────────────────────────────────
    # Income não tem is_active_on — filtrar por is_recurring
    rendas_ativas = _Inc.query.filter(
        _Inc.user_id == current_user.id,
        _Inc.is_recurring == True,
    ).all()
    from app.utils import salarios_mes_mapa, valor_renda_no_mes
    _sal_rel = salarios_mes_mapa(current_user.id)
    for r in rendas_ativas:   # valor do mês (salário calculado, se houver)
        r.valor_mes = valor_renda_no_mes(r, filter_year, filter_month, _sal_rel)
    total_renda = sum(r.valor_mes for r in rendas_ativas)

    # ── 2. Gastos fixos ───────────────────────────────────────────────────
    # Gastos fixos = lógica EXATA do fluxo de caixa coluna "Fixos":
    # - Só expenses onde payer_id = current_user (gastos de outros são ignorados)
    # - valor = expense.amount - shares de outros (o que me cabe)
    gastos_fixos = []
    total_fixo = 0.0
    for exp in Expense.query.filter(
        Expense.payer_id == current_user.id,
        Expense.kind == "recorrente",
    ).order_by(Expense.description).all():
        if not exp.is_active_on(filter_year, filter_month):
            continue
        # Subtrair shares de outros (o que me repassam)
        shares_outros = ExpenseShare.query.filter(
            ExpenseShare.expense_id == exp.id,
            ExpenseShare.user_id != current_user.id,
        ).all()
        repasse = sum(float(s.share_amount) for s in shares_outros)
        minha_parte = max(0.0, round(float(exp.amount) - repasse, 2))

        # Label de parcela e flag de última
        parc_label = ""
        is_ultima_fixo = False
        if exp.recurrence_months:
            md = (filter_year - exp.spent_at.year) * 12 + (filter_month - exp.spent_at.month) + 1
            parc_label = f" ({md}/{exp.recurrence_months})"
            is_ultima_fixo = (md == exp.recurrence_months)

        entries = CardEntry.query.filter(
            CardEntry.expense_id == exp.id,
            CardEntry.billing_month == _mes,
            CardEntry.status == "ativo",
        ).order_by(CardEntry.entry_date).all()

        gastos_fixos.append({
            "desc": exp.description + parc_label,
            "planned": minha_parte,
            "entries": entries,
            "is_ultima": is_ultima_fixo,
        })
        total_fixo += minha_parte
    # Saldo = Renda Fixa - Total (minha parte) → igual ao fluxo de caixa
    saldo_proj_fixo = total_renda - total_fixo  # parcial (sem eventuais ainda)

    # Gastos eventuais do mês: CardEntries do mês sem expense_id OU de expenses pontuais
    # Busca entries do usuário no billing_month que não são expenses recorrentes
    gastos_eventuais = []
    total_eventual = 0.0

    # 1. Expenses pontual com lançamentos no mês (via CardEntry.expense_id)
    _ev_exps = Expense.query.filter(
        Expense.payer_id == current_user.id,
        Expense.kind == "pontual",
    ).all()
    _ev_exp_ids = {e.id for e in _ev_exps}

    # 2. CardEntries do mês vinculadas a expenses pontuais
    _ev_entries = CardEntry.query.filter(
        CardEntry.user_id == current_user.id,
        CardEntry.billing_month == _mes,
        CardEntry.status == "ativo",
        CardEntry.expense_id.in_(_ev_exp_ids),
    ).all() if _ev_exp_ids else []

    # Agrupar por expense_id
    from collections import defaultdict
    _ev_por_exp = defaultdict(list)
    for e in _ev_entries:
        _ev_por_exp[e.expense_id].append(e)

    NOME_PLANEJADO_CARTAO = "CARTAO PARCELADO"
    for exp_id, entries_ev in _ev_por_exp.items():
        exp = Expense.query.get(exp_id)
        if not exp:
            continue
        # Excluir o gasto planejado de cartão — será tratado como excedente
        if exp.description.upper().strip() == NOME_PLANEJADO_CARTAO.upper():
            continue
        total_ev_entry = sum(float(e.amount) for e in entries_ev)
        shares_out = ExpenseShare.query.filter(
            ExpenseShare.expense_id == exp_id,
            ExpenseShare.user_id != current_user.id,
        ).all()
        repasse_ev = sum(float(s.share_amount) for s in shares_out)
        minha_ev = max(0.0, round(total_ev_entry - repasse_ev, 2))
        gastos_eventuais.append({
            "desc": exp.description,
            "planned": minha_ev,
        })
        total_eventual += minha_ev
    # Parcelados projetados do mês — mesma fonte unificada (por_mes_pi)
    pis_mes = por_mes_pi.get(_mes, [])
    total_parcelados = sum(float(p.amount) for p in pis_mes)

    # Planejado de cartão: gasto "Cartão Parcelado" (mesma regra do menu)
    _planned_cards = planejado_cartao_parcelado(current_user.id) or 0.0

    excedente_parcelados = max(0.0, round(total_parcelados - _planned_cards, 2))
    if excedente_parcelados > 0:
        def _brl_fmt(v):
            return "R$ {:,.2f}".format(v).replace(",","X").replace(".",",").replace("X",".")
        gastos_eventuais.append({
            "desc": f"Excedente Parcelados ({_brl_fmt(total_parcelados)} projetado − {_brl_fmt(_planned_cards)} planejado)",
            "planned": excedente_parcelados,
        })
        total_eventual += excedente_parcelados

    # Excedentes de outras categorias de cartão (Mercado, Avulso, etc.) —
    # mesma lógica e mesma função (get_consolidated_cards) que o Fluxo de
    # Caixa já usa, pra não ficar uma conta divergente aqui no relatório.
    from app.utils import get_consolidated_cards as _gcc_rel
    _consolidated_rel = _gcc_rel(current_user.id, filter_year, filter_month)
    for _key_cc, _grp_cc in _consolidated_rel.items():
        if "cartao parcelado" in _key_cc.lower() or "cartão parcelado" in _key_cc.lower():
            continue  # já contabilizado acima, via planned_installments
        if _grp_cc["planned"] > 0 and _grp_cc["total"] > _grp_cc["planned"]:
            _exc_cc_rel = round(_grp_cc["total"] - _grp_cc["planned"], 2)
            gastos_eventuais.append({
                "desc": f"Excedente: {_key_cc}",
                "planned": _exc_cc_rel,
            })
            total_eventual += _exc_cc_rel

    # Saldo final = Renda - Fixos - Eventuais (inclui parcelados)
    saldo_final = total_renda - total_fixo - total_eventual

    # 3. Expenses pontuais sem lançamento: usar spent_at do mês
    _ev_with_entries = set(_ev_por_exp.keys())
    for exp in _ev_exps:
        if exp.id in _ev_with_entries:
            continue
        # Excluir gasto planejado de cartão (tratado como excedente)
        if exp.description.upper().strip() == NOME_PLANEJADO_CARTAO.upper():
            continue
        if not (exp.spent_at and exp.spent_at.year == filter_year
                and exp.spent_at.month == filter_month):
            continue
        shares_out = ExpenseShare.query.filter(
            ExpenseShare.expense_id == exp.id,
            ExpenseShare.user_id != current_user.id,
        ).all()
        repasse_ev = sum(float(s.share_amount) for s in shares_out)
        minha_ev = max(0.0, round(float(exp.amount) - repasse_ev, 2))
        gastos_eventuais.append({
            "desc": exp.description,
            "planned": minha_ev,
        })
        total_eventual += minha_ev

    # Saldo final = Renda - Fixos - Eventuais (inclui parcelados)
    saldo_final = total_renda - total_fixo - total_eventual

    # ── 3. Saldo detalhado entre membros ─────────────────────────────────
    others = _User.query.filter(_User.id != current_user.id).all()
    membros_detalhe = []
    for o in others:
        # Gastos que eu paguei e divido com o outro
        exps_meus = db.session.query(Expense, ExpenseShare).join(
            ExpenseShare, ExpenseShare.expense_id == Expense.id
        ).filter(
            Expense.payer_id == current_user.id,
            ExpenseShare.user_id == o.id,
        ).all()
        itens_a_receber = []
        for exp, share in exps_meus:
            if not exp.is_active_on(filter_year, filter_month):
                continue
            # Parcela calculada pela recorrência
            if exp.recurrence_months:
                _md = (filter_year - exp.spent_at.year)*12 + (filter_month - exp.spent_at.month) + 1
                _parc = f"{_md}/{exp.recurrence_months}"
            elif exp.kind == "pontual":
                _parc = "Avulso"
            else:
                _parc = "Recorrente"
            _dt_str = exp.spent_at.strftime("%d/%m/%Y") if exp.spent_at else "—"
            itens_a_receber.append({
                "desc": exp.description,
                "share": float(share.share_amount),
                "data_str": _dt_str,
                "parcela": _parc,
            })
        exps_dele = db.session.query(Expense, ExpenseShare).join(
            ExpenseShare, ExpenseShare.expense_id == Expense.id
        ).filter(
            Expense.payer_id == o.id,
            ExpenseShare.user_id == current_user.id,
        ).all()
        itens_a_pagar = []
        for exp, share in exps_dele:
            if not exp.is_active_on(filter_year, filter_month):
                continue
            if exp.recurrence_months:
                _md2 = (filter_year - exp.spent_at.year)*12 + (filter_month - exp.spent_at.month) + 1
                _parc2 = f"{_md2}/{exp.recurrence_months}"
            elif exp.kind == "pontual":
                _parc2 = "Avulso"
            else:
                _parc2 = "Recorrente"
            _dt_str2 = exp.spent_at.strftime("%d/%m/%Y") if exp.spent_at else "—"
            itens_a_pagar.append({
                "desc": exp.description,
                "share": float(share.share_amount),
                "data_str": _dt_str2,
                "parcela": _parc2,
            })
        # Ordenar: última parcela primeiro; destacar última
        def _sort_key(item):
            parc = item.get("parcela", "")
            try:
                no, tot = parc.split("/")
                return (0 if int(no) == int(tot) else 1, -int(no))
            except Exception:
                return (1, 0)

        def _enrich(lst):
            for item in lst:
                parc = item.get("parcela", "")
                try:
                    no, tot = parc.split("/")
                    item["is_ultima"] = int(no) == int(tot)
                except Exception:
                    item["is_ultima"] = False
            return sorted(lst, key=_sort_key)

        itens_a_receber = _enrich(itens_a_receber)
        itens_a_pagar   = _enrich(itens_a_pagar)
        saldo = sum(i["share"] for i in itens_a_receber) - sum(i["share"] for i in itens_a_pagar)

        membros_detalhe.append({
            "name": o.full_name,
            "a_receber": itens_a_receber,
            "a_pagar": itens_a_pagar,
            "saldo": saldo,
        })

    # ── 4. Projeção parcelados: mês atual + próximos 12 meses ─────────────
    projecao_12 = []
    for _step in range(0, 13):
        _pmo = filter_month + _step - 1
        _pyr = filter_year + _pmo // 12
        _pmo = (_pmo % 12) + 1
        _proj_mes = f"{_pyr}-{_pmo:02d}"
        pis = por_mes_pi.get(_proj_mes, [])
        total_pi = sum(float(p.amount) for p in pis)
        # Marcar últimas parcelas
        pis_detail = []
        for p in pis:
            is_ultima = (p.installment_no == p.installments) if p.installments else False
            pis_detail.append({
                "desc": p.description,
                "amount": float(p.amount),
                "parcela": f"{p.installment_no}/{p.installments}" if p.installments else "—",
                "is_ultima": is_ultima,
            })
        # Ordenar: últimas parcelas primeiro
        pis_detail.sort(key=lambda x: (0 if x["is_ultima"] else 1, x["desc"]))
        ultimas = [p for p in pis_detail if p["is_ultima"]]
        projecao_12.append({
            "mes": _proj_mes,
            "label": f"{MESES_PT[_pmo-1][:3]}/{_pyr}",
            "parcelados": total_pi,
            "pis": pis_detail,
            "tem_ultima": len(ultimas) > 0,
            "n_ultimas": len(ultimas),
            "is_atual": _step == 0,
        })

    # Pré-carregar cashflow dos anos relevantes para o loop de projeção
    from app.utils import get_yearly_cashflow as _gyc
    _anos_necessarios = set()
    for _st_pre in range(-6, 13):
        _bm_pre = filter_month + _st_pre - 1
        _yr_pre = filter_year + _bm_pre // 12
        _anos_necessarios.add(_yr_pre)
    _cf_cache = {}
    for _yr_c in _anos_necessarios:
        _meses_c = _gyc(current_user.id, _yr_c)
        for _mc in _meses_c:
            _cf_cache[(_yr_c, _mc["month"])] = _mc

    # Projeção de saldo: 6 meses anteriores + atual + 12 futuros
    # (mesma função usada pela coluna Saldo do Fluxo de Caixa)
    from app.utils import saldo_projetado_meses
    _meses_proj = []
    for _st in range(-6, 13):
        _base_m = filter_month + _st - 1
        _meses_proj.append((_st, filter_year + _base_m // 12, (_base_m % 12) + 1))
    _proj = saldo_projetado_meses(current_user.id,
                                  [(y, m) for _, y, m in _meses_proj],
                                  cf_cache=_cf_cache)
    projecao_saldo = []
    for _st, _pyr_s, _pmo_s in _meses_proj:
        projecao_saldo.append(dict(
            _proj[(_pyr_s, _pmo_s)],
            label=f"{MESES_PT[_pmo_s-1]}/{_pyr_s}",
            mes=f"{_pyr_s}-{_pmo_s:02d}",
            is_atual=_st == 0,
            is_passado=_st < 0,
        ))

    # Andamento do Mês: gastos da casa selecionados com percentual
    # (mesma função usada pelo agente noturno de alertas)
    from app.agente_andamento import calcular_andamento, hoje_brasilia
    andamento_mes, _pct_mes_ideal = calcular_andamento(current_user.id, _mes, hoje_brasilia())

    # Gastos que o usuário pode incluir no Andamento (ainda não incluídos)
    _ids_andamento = {a["expense_id"] for a in andamento_mes}
    gastos_disponiveis = [
        e for e in Expense.query.filter(Expense.payer_id == current_user.id)
                                .order_by(Expense.description).all()
        if e.id not in _ids_andamento
    ]

    return render_template("DASHBOARD/relatorio_membros.html",
                           mes_label=mes_label, mes=_mes,
                           prev_mes=prev_mes, next_mes=next_mes,
                           hoje=today.strftime("%d/%m/%Y"),
                           user=current_user,
                           rendas_ativas=rendas_ativas,
                           total_renda=total_renda,
                           gastos_fixos=gastos_fixos,
                           total_fixo=total_fixo,
                           saldo_proj_fixo=saldo_proj_fixo,
                           gastos_eventuais=gastos_eventuais,
                           total_eventual=total_eventual,
                           saldo_final=saldo_final,
                           membros_detalhe=membros_detalhe,
                           projecao_12=projecao_12,
                           projecao_saldo=projecao_saldo,
                           andamento_mes=andamento_mes,
                           gastos_disponiveis=gastos_disponiveis,
                           pct_mes_ideal=_pct_mes_ideal)


def _voltar_andamento():
    mes = request.form.get("mes", "")
    if mes:
        return redirect(url_for("dashboard.relatorio_membros", mes=mes) + "#andamento")
    return redirect(url_for("dashboard.relatorio_membros") + "#andamento")


@dashboard_bp.route("/relatorio/andamento/incluir", methods=["POST"])
@login_required
def andamento_incluir():
    """Inclui um gasto no Andamento do Mês (mesmo flag do painel)."""
    try:
        exp_id = int(request.form.get("expense_id", "0"))
    except ValueError:
        exp_id = 0
    exp = Expense.query.get(exp_id) if exp_id else None
    if not exp or exp.payer_id != current_user.id:
        flash("Gasto inválido.", "danger")
        return _voltar_andamento()
    try:
        hh = HouseholdExpense.query.filter_by(expense_id=exp_id).first()
        if not hh:
            _outro = User.query.filter(User.id != current_user.id).first()
            hh = HouseholdExpense(
                expense_id=exp_id,
                owner_id=current_user.id,
                shared_with_id=_outro.id if _outro else current_user.id,
            )
            db.session.add(hh)
        elif hh.owner_id != current_user.id and hh.shared_with_id != current_user.id:
            hh.owner_id = current_user.id
        _max = db.session.query(db.func.max(HouseholdExpense.display_order)).filter(
            or_(HouseholdExpense.owner_id == current_user.id,
                HouseholdExpense.shared_with_id == current_user.id)
        ).scalar() or 0
        hh.show_on_dashboard = True
        hh.display_order = _max + 1
        db.session.commit()
        flash(f"“{exp.description}” incluído no Andamento do Mês.", "success")
    except Exception as _e:
        db.session.rollback()
        flash(f"Erro ao incluir: {_e}", "danger")
    return _voltar_andamento()


@dashboard_bp.route("/relatorio/andamento/remover", methods=["POST"])
@login_required
def andamento_remover():
    """Retira um gasto do Andamento do Mês (não apaga o gasto)."""
    try:
        exp_id = int(request.form.get("expense_id", "0"))
    except ValueError:
        exp_id = 0
    hh = HouseholdExpense.query.filter_by(expense_id=exp_id).first() if exp_id else None
    if hh and (hh.owner_id == current_user.id or hh.shared_with_id == current_user.id):
        try:
            hh.show_on_dashboard = False
            db.session.commit()
        except Exception as _e:
            db.session.rollback()
            flash(f"Erro ao remover: {_e}", "danger")
    return _voltar_andamento()




@dashboard_bp.route("/configurar-gastos-casa")
@login_required
def configurar_gastos_casa():
    # Todos os gastos do usuário (qualquer categoria)
    todos_gastos = Expense.query.filter(
        Expense.payer_id == current_user.id
    ).order_by(Expense.description).all()

    # Mapa expense_id -> HouseholdExpense existente
    hh_map = {hh.expense_id: hh for hh in HouseholdExpense.query.filter(
        or_(HouseholdExpense.owner_id == current_user.id,
            HouseholdExpense.shared_with_id == current_user.id)
    ).all()}

    # Montar lista com estado de seleção e ordem
    itens = []
    for exp in todos_gastos:
        hh = hh_map.get(exp.id)
        itens.append({
            "expense": exp,
            "hh": hh,
            "pinned": hh.show_on_dashboard if hh else False,
            "order": hh.display_order if hh else 999,
        })
    # Mostrar selecionados primeiro, depois o restante
    itens.sort(key=lambda x: (0 if x["pinned"] else 1, x["order"], x["expense"].description))

    return render_template("DASHBOARD/configurar_gastos_casa.html", itens=itens)


@dashboard_bp.route("/configurar-gastos-casa/salvar", methods=["POST"])
@login_required
def salvar_config_gastos_casa():
    ids_ordenados = request.form.getlist("ordem")
    selecionados  = set(request.form.getlist("exp_ids"))

    try:
        for idx, exp_id_str in enumerate(ids_ordenados):
            try:
                exp_id = int(exp_id_str)
            except Exception:
                continue

            exp = Expense.query.get(exp_id)
            if not exp or exp.payer_id != current_user.id:
                continue

            pinned = exp_id_str in selecionados

            # Buscar HH do usuário atual apenas
            hh = HouseholdExpense.query.filter_by(
                expense_id=exp_id,
                owner_id=current_user.id
            ).first()

            if pinned:
                if not hh:
                    # Verificar se existe para outro owner e deletar primeiro
                    hh_outro = HouseholdExpense.query.filter_by(expense_id=exp_id).first()
                    if hh_outro:
                        hh = hh_outro
                        hh.owner_id = current_user.id
                    else:
                        # shared_with_id: usar o outro membro da casa
                        _outro = User.query.filter(User.id != current_user.id).first()
                        hh = HouseholdExpense(
                            expense_id=exp_id,
                            owner_id=current_user.id,
                            shared_with_id=_outro.id if _outro else current_user.id,
                        )
                        db.session.add(hh)
                        db.session.flush()
                hh.show_on_dashboard = True
                hh.display_order = idx
            else:
                if hh:
                    hh.show_on_dashboard = False

        db.session.commit()
        flash("Configuração salva com sucesso.", "success")
    except Exception as _e:
        db.session.rollback()
        flash(f"Erro ao salvar: {_e}", "danger")

    return redirect(url_for("dashboard.index"))


# ─────────────────────────────────────────────────────────────
#  Notificações (avisos do agente do Andamento do Mês)
# ─────────────────────────────────────────────────────────────
@dashboard_bp.route("/notificacoes")
@login_required
def notificacoes():
    from app.models import Notificacao
    from app.agente_andamento import TOLERANCIA_PP
    import os as _os
    itens = (Notificacao.query.filter_by(user_id=current_user.id)
             .order_by(Notificacao.created_at.desc()).limit(100).all())
    # Entrar em Meus Avisos já marca tudo como lido (o "•" segue nesta visita)
    for n in itens:
        n.nova = not n.lida
    if Notificacao.query.filter_by(user_id=current_user.id, lida=False).first():
        Notificacao.query.filter_by(user_id=current_user.id, lida=False).update({"lida": True})
        db.session.commit()

    from app.models import PushInscricao
    from app.agente_andamento import (cartoes_ultimo_lancamento, CARTAO_ALERTA_DIAS,
                                      hoje_brasilia)
    cartoes = cartoes_ultimo_lancamento(current_user.id, hoje_brasilia())
    lista_aparelhos = (PushInscricao.query.filter_by(user_id=current_user.id)
                       .order_by(PushInscricao.created_at.desc()).all())
    aparelhos = len(lista_aparelhos)
    from app.webpush import rotulo_aparelho
    tem_celular = any(rotulo_aparelho(a.aparelho) in ("Android", "iPhone") and not a.expirado_em
                      for a in lista_aparelhos)

    return render_template("notificacoes.html", itens=itens,
                           lista_aparelhos=lista_aparelhos,
                           cartoes=cartoes, cartao_alerta_dias=CARTAO_ALERTA_DIAS,
                           aparelhos=aparelhos, tem_celular=tem_celular,
                           hora=_os.environ.get("AGENTE_ANDAMENTO_HORA", "21"),
                           minuto=int(_os.environ.get("AGENTE_ANDAMENTO_MINUTO", "0")))


@dashboard_bp.route("/notificacoes/lidas", methods=["POST"])
@login_required
def notificacoes_lidas():
    from app.models import Notificacao
    Notificacao.query.filter_by(user_id=current_user.id, lida=False).update({"lida": True})
    db.session.commit()
    return redirect(url_for("dashboard.notificacoes"))


@dashboard_bp.route("/notificacoes/abrir/<int:nid>")
@login_required
def notificacao_abrir(nid):
    from app.models import Notificacao
    n = Notificacao.query.filter_by(id=nid, user_id=current_user.id).first_or_404()
    n.lida = True
    db.session.commit()
    return redirect(n.link or url_for("dashboard.notificacoes"))


@dashboard_bp.route("/notificacoes/rodar-agora", methods=["POST"])
@login_required
def notificacoes_rodar_agora():
    """Roda o agente na hora, só para o usuário logado (para testar)."""
    from flask import current_app
    from app.agente_andamento import rodar_agente
    res = rodar_agente(current_app._get_current_object(), forcar=True,
                       somente_user_id=current_user.id)
    n = len(res.get(current_user.id, []))
    flash(f"Agente executado: {n} mudança(s) desde a última verificação." if n
          else "Agente executado: nenhuma mudança desde a última verificação.",
          "success")
    return redirect(url_for("dashboard.notificacoes"))


# ─────────────────────────────────────────────────────────────
#  App no celular (PWA) + notificações push
# ─────────────────────────────────────────────────────────────
@dashboard_bp.route("/sw.js")
def service_worker():
    from flask import send_from_directory, current_app
    import os as _os
    resp = send_from_directory(_os.path.join(current_app.static_folder, "pwa"), "sw.js",
                               mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@dashboard_bp.route("/manifest.webmanifest")
def manifest():
    from flask import jsonify
    resp = jsonify({
        "name": "Nosso Dindin",
        "short_name": "Dindin",
        "start_url": "/dashboard",
        "scope": "/",
        "display": "standalone",
        "background_color": "#1a1612",
        "theme_color": "#d97757",
        "lang": "pt-BR",
        "icons": [
            {"src": "/static/pwa/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/pwa/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/static/pwa/icon-maskable-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "maskable"},
        ],
    })
    resp.mimetype = "application/manifest+json"
    return resp


@dashboard_bp.route("/push/chave")
@login_required
def push_chave():
    from flask import jsonify
    from app.webpush import chaves_vapid
    return jsonify({"publicKey": chaves_vapid()[1]})


@dashboard_bp.route("/push/inscrever", methods=["POST"])
@login_required
def push_inscrever():
    from flask import jsonify
    from app.models import PushInscricao
    d = request.get_json(silent=True) or {}
    endpoint = d.get("endpoint")
    keys = d.get("keys") or {}
    if not endpoint or not keys.get("p256dh") or not keys.get("auth"):
        return jsonify({"ok": False, "erro": "inscrição inválida"}), 400
    uid = current_user.id
    insc = PushInscricao.query.filter_by(endpoint=endpoint).first()
    if insc is not None and insc.expirado_em is not None:
        # O serviço de push já disse que este endereço morreu (404/410).
        # Reenviar o mesmo endereço não adianta: o aparelho precisa gerar outro.
        return jsonify({"ok": False, "renovar": True,
                        "erro": "endereço antigo recusado — gerando um novo"})
    if insc is None:
        insc = PushInscricao(endpoint=endpoint)
    insc.user_id = uid
    insc.p256dh = keys["p256dh"]
    insc.auth = keys["auth"]
    insc.aparelho = (request.headers.get("User-Agent") or "")[:200]
    insc.expirado_em = None
    insc.ultimo_erro = None
    if "instalado" in d:
        insc.instalado = bool(d.get("instalado"))
    db.session.add(insc)
    db.session.flush()
    # Inscrições expiradas deste mesmo aparelho já foram substituídas por esta.
    from app.webpush import rotulo_aparelho
    tipo = rotulo_aparelho(insc.aparelho)
    for velha in PushInscricao.query.filter(PushInscricao.user_id == uid,
                                            PushInscricao.expirado_em.isnot(None),
                                            PushInscricao.id != insc.id).all():
        if rotulo_aparelho(velha.aparelho) == tipo:
            db.session.delete(velha)
    db.session.commit()
    return jsonify({"ok": True})


@dashboard_bp.route("/push/cancelar", methods=["POST"])
@login_required
def push_cancelar():
    from flask import jsonify
    from app.models import PushInscricao
    d = request.get_json(silent=True) or {}
    PushInscricao.query.filter_by(user_id=current_user.id, endpoint=d.get("endpoint")).delete()
    db.session.commit()
    return jsonify({"ok": True})


@dashboard_bp.route("/push/testar", methods=["POST"])
@login_required
def push_testar():
    from flask import jsonify
    from app.webpush import enviar_para_usuario
    erros = []
    n = enviar_para_usuario(current_user.id, {
        "title": "🔔 Nosso Dindin",
        "body": "Notificações ativadas! Você vai receber o resumo do Andamento todo dia à noite.",
        "url": "/notificacoes", "tag": "teste"}, erros)
    return jsonify({"ok": n > 0, "enviados": n, "erro": "; ".join(erros) or None})


# ─────────────────────────────────────────────────────────────
#  Metas por parte do ciclo (Evolução diária do Andamento)
# ─────────────────────────────────────────────────────────────
def _valor_br(txt):
    """'1.234,56' / '1234.56' / '300' → float (ou None)."""
    t = (txt or "").strip().replace("R$", "").replace(" ", "")
    if not t:
        return None
    import re as _re
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif _re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")          # "1.000" / "12.500" = milhar
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v >= 0 else None


@dashboard_bp.route("/andamento/metas/<int:expense_id>", methods=["POST"])
@login_required
def salvar_metas_partes(expense_id):
    import json
    from app.models import MetaParte
    exp = Expense.query.get_or_404(expense_id)
    hh = HouseholdExpense.query.filter_by(expense_id=expense_id).first()
    if exp.payer_id != current_user.id and not (hh and hh.owner_id == current_user.id):
        abort(403)
    try:
        n = int(request.form.get("n_partes", "0"))
    except ValueError:
        n = 0
    cfg = MetaParte.query.filter_by(user_id=current_user.id, expense_id=expense_id).first()
    if n <= 0:
        if cfg:
            db.session.delete(cfg)
            db.session.commit()
        flash(f"Divisão do mês removida de “{exp.description}”.", "info")
    else:
        n = min(n, 5)
        metas = []
        for i in range(1, n + 1):
            v = _valor_br(request.form.get(f"meta_{i}"))
            metas.append(round(v, 2) if v is not None else round(float(exp.amount) / n, 2))
        if cfg is None:
            cfg = MetaParte(user_id=current_user.id, expense_id=expense_id, n_partes=n, metas="[]")
            db.session.add(cfg)
        cfg.n_partes = n
        cfg.metas = json.dumps(metas)
        cfg.updated_at = datetime.utcnow()
        db.session.commit()
        total = sum(metas)
        flash(f"“{exp.description}”: mês dividido em {n} parte(s), metas somando "
              f"R$ {total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + ".", "success")
    destino = request.form.get("voltar") or url_for("dashboard.index")
    if not destino.startswith("/"):
        destino = url_for("dashboard.index")
    return redirect(destino + f"#metas-{expense_id}")
