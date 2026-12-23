from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from flask import Blueprint, render_template, redirect, url_for, flash, request, abort
from flask_login import login_required, current_user
from sqlalchemy import or_
from app import db
from app.models import Expense, ExpenseShare, User, Card, CardEntry, HouseholdExpense

expenses_bp = Blueprint("expenses", __name__)

CATEGORIES = ['Alimentação', 'Transporte', 'Saúde', 'Educação', 'Moradia',
              'Lazer', 'Vestuário', 'Beleza', 'Serviços', 'Contas', 'Outros']


def _parse_decimal(s):
    if not s:
        return None
    try:
        return Decimal(str(s).replace(".", "").replace(",", ".").strip())
    except (InvalidOperation, ValueError):
        return None


def _sync_card_entry(expense, old_card_id=None):
    """
    Sincroniza APENAS o lançamento automático no cartão.
    NUNCA toca em lançamentos avulsos (importados ou cadastrados manualmente).
    Lançamentos automáticos são identificados pelo notes "Lançamento automático".
    """
    def is_auto(entry):
        return entry.notes and "Lançamento automático" in entry.notes

    # Remove lançamento automático do cartão antigo se mudou de cartão
    if old_card_id and old_card_id != expense.card_id:
        old_entry = CardEntry.query.filter_by(
            expense_id=expense.id, card_id=old_card_id
        ).first()
        if old_entry and is_auto(old_entry):
            db.session.delete(old_entry)

    # Se cartão foi desvinculado, remove apenas lançamento automático
    if not expense.card_id:
        for e in CardEntry.query.filter_by(expense_id=expense.id).all():
            if is_auto(e):
                db.session.delete(e)
        return

    # Busca lançamento automático existente neste cartão
    auto_entry = None
    for e in CardEntry.query.filter_by(expense_id=expense.id, card_id=expense.card_id).all():
        if is_auto(e):
            auto_entry = e
            break

    if auto_entry is None:
        auto_entry = CardEntry(
            card_id=expense.card_id,
            user_id=expense.payer_id,
            expense_id=expense.id,
            notes=f"Lançamento automático — {expense.kind}",
        )
        db.session.add(auto_entry)

    auto_entry.description = expense.description
    auto_entry.amount = expense.amount
    auto_entry.entry_date = expense.spent_at
    auto_entry.category = expense.category
    auto_entry.installments = expense.recurrence_months or 1
    auto_entry.installment_no = 1
    auto_entry.status = "ativo"
    auto_entry.notes = f"Lançamento automático — {expense.kind}"


def _soma_subgastos(expense):
    """Soma dos sub-gastos com valor; None se nenhum sub-gasto tem valor."""
    vals = [Decimal(str(sub.valor)) for sub in (expense.subcategorias or [])
            if sub.valor is not None]
    if not vals:
        return None
    return sum(vals, Decimal("0")).quantize(Decimal("0.01"))


def _aplicar_novo_valor(expense, novo):
    """Troca o valor do gasto e ajusta divisões e o lançamento automático no cartão."""
    antigo = Decimal(str(expense.amount or 0))
    novo = Decimal(str(novo))
    expense.amount = novo
    for sh in expense.shares:
        if expense.share_mode == "split" and antigo > 0:
            sh.share_amount = (Decimal(str(sh.share_amount)) * novo / antigo).quantize(Decimal("0.01"))
        else:
            sh.share_amount = novo
    _sync_card_entry(expense, expense.card_id)


def _recalcular_pelos_subgastos(expense):
    """Se o gasto tem sub-gastos com valor, o valor orçado vira a soma deles."""
    total = _soma_subgastos(expense)
    if total is not None and total > 0 and total != Decimal(str(expense.amount or 0)):
        _aplicar_novo_valor(expense, total)
        return total
    return None


@expenses_bp.route("/")
@login_required
def list_expenses():
    import calendar as _cal
    today = date.today()

    q_text       = request.args.get("q", "").strip()
    cat_filter   = request.args.get("category", "")
    share_filter = request.args.get("share_mode", "")
    val_min      = request.args.get("val_min", "")
    val_max      = request.args.get("val_max", "")
    # Mês padrão = mês atual
    # Mês: se ?mes= fornecido explicitamente, respeitar mesmo fechado.
    # Sem parâmetro: usar primeiro mês aberto.
    from app.utils import get_open_billing_month as _gobm_exp
    _mes_param_exp = request.args.get("mes")
    if _mes_param_exp:
        mes_filter = _mes_param_exp  # navegação manual — respeitar mesmo fechado
    else:
        mes_filter = _gobm_exp(current_user.id, today.strftime("%Y-%m"))

    def _add_months(dt, n):
        month = dt.month - 1 + n
        year2 = dt.year + month // 12
        month = month % 12 + 1
        day = min(dt.day, _cal.monthrange(year2, month)[1])
        return dt.replace(year=year2, month=month, day=day)

    try:
        filter_year  = int(mes_filter[:4])
        filter_month = int(mes_filter[5:7])
    except (ValueError, IndexError):
        filter_year, filter_month = today.year, today.month

    # Busca todos os gastos do usuário
    query = Expense.query.outerjoin(ExpenseShare).filter(
        or_(Expense.payer_id == current_user.id,
            ExpenseShare.user_id == current_user.id)
    ).distinct()

    if q_text:
        query = query.filter(Expense.description.ilike(f"%{q_text}%"))
    if cat_filter:
        query = query.filter(Expense.category == cat_filter)
    if share_filter:
        query = query.filter(Expense.share_mode == share_filter)
    if val_min:
        v = _parse_decimal(val_min)
        if v:
            query = query.filter(Expense.amount >= v)
    if val_max:
        v = _parse_decimal(val_max)
        if v:
            query = query.filter(Expense.amount <= v)

    all_expenses = query.order_by(Expense.spent_at.desc()).all()

    # Filtra apenas gastos ativos no mês selecionado
    expenses = [e for e in all_expenses if e.is_active_on(filter_year, filter_month)]

    # Inclui também gastos compartilhados onde o usuário é devedor (share_mode != solo, payer != user)
    shared_ids = {e.id for e in expenses}
    from app.models import ExpenseShare as _ES2
    debitos_shares = _ES2.query.filter_by(user_id=current_user.id).all()
    for s in debitos_shares:
        e = Expense.query.get(s.expense_id)
        if not e or e.id in shared_ids:
            continue
        if e.payer_id == current_user.id:
            continue
        if e.share_mode == "solo":
            continue
        if e.is_active_on(filter_year, filter_month):
            expenses.append(e)
            shared_ids.add(e.id)

    # Parcelas de cartão que impactam o mês (sem vínculo com gasto fixo)
    parcelados_no_mes = []
    entries_parc = CardEntry.query.filter_by(
        user_id=current_user.id, kind="parcelado", status="ativo"
    ).all()
    expense_ids_ja = {e.id for e in expenses}
    from app.utils import chave_serie_parcela as _csp
    _vistos_parc = set()
    for ce in entries_parc:
        if not ce.installments or not ce.installment_no:
            continue
        if ce.expense_id and ce.expense_id in expense_ids_ja:
            continue
        first = _add_months(ce.entry_date, 1 - ce.installment_no)
        _serie = _csp(ce.card_id, ce.description, ce.installments, ce.amount)
        for i in range(ce.installment_no, ce.installments + 1):
            d = _add_months(first, i - 1)
            if d.year == filter_year and d.month == filter_month:
                if (_serie, i) in _vistos_parc:
                    break
                _vistos_parc.add((_serie, i))
                parcelados_no_mes.append({
                    "description": ce.description,
                    "amount": float(ce.amount),
                    "parcela": f"{i}/{ce.installments}",
                    "category": ce.category or "—",
                    "card_id": ce.card_id,
                })
                break

    # Totais do mês selecionado (antes de acrescentar os eventuais futuros)
    total_paid = sum(float(e.amount) for e in expenses
                     if e.payer_id == current_user.id)

    # Consolidado: fixos do mês × eventuais do mês × eventuais futuros
    fixos_mes = [e for e in expenses if e.kind == "recorrente"]
    eventuais_mes = [e for e in expenses if e.kind != "recorrente"]
    _ids_mes = {e.id for e in expenses}
    eventuais_futuros = sorted(
        [e for e in all_expenses
         if e.kind != "recorrente" and e.id not in _ids_mes
         and (e.spent_at.year, e.spent_at.month) > (filter_year, filter_month)],
        key=lambda e: e.spent_at)
    total_fixos = round(sum(float(e.amount) for e in fixos_mes), 2)
    total_eventuais = round(sum(float(e.amount) for e in eventuais_mes), 2)
    total_futuros = round(sum(float(e.amount) for e in eventuais_futuros), 2)
    # Lista: mês selecionado + eventuais futuros (eventuais passados não aparecem)
    expenses = expenses + eventuais_futuros
    futuros_ids = {e.id for e in eventuais_futuros}

    # O que outros devem a você = shares de outros usuários em gastos que você pagou
    total_repassado = 0.0
    for e in expenses:
        if e.payer_id != current_user.id:
            continue
        for s in e.shares:
            if s.user_id != current_user.id:
                total_repassado += float(s.share_amount)

    # Sua cota = o que você pagou - o que outros lhe devem
    total_my_share = round(total_paid - total_repassado, 2)

    mes_nome = _cal.month_name[filter_month]
    MESES_PT_E = ["Janeiro","Fevereiro","Março","Abril","Maio","Junho",
                  "Julho","Agosto","Setembro","Outubro","Novembro","Dezembro"]
    mes_label = f"{MESES_PT_E[filter_month-1]}/{filter_year}"
    prev_mes = f"{filter_year-1}-12" if filter_month == 1 else f"{filter_year}-{filter_month-1:02d}"
    next_mes = f"{filter_year+1}-01" if filter_month == 12 else f"{filter_year}-{filter_month+1:02d}"

    # Cartões do usuário para exibir nome na lista
    user_cards = {c.id: c for c in Card.query.filter_by(
        user_id=current_user.id, is_active=True).all()}

    return render_template("expenses/list.html",
                           expenses=expenses,
                           total_fixos=total_fixos, total_eventuais=total_eventuais,
                           total_futuros=total_futuros, futuros_ids=futuros_ids,
                           n_fixos=len(fixos_mes), n_eventuais=len(eventuais_mes),
                           n_futuros=len(eventuais_futuros),
                           total_paid=total_paid,
                           total_my_share=total_my_share,
                           categories=CATEGORIES,
                           user_cards=user_cards,
                           q=q_text, cat_filter=cat_filter,
                           share_filter=share_filter,
                           val_min=val_min, val_max=val_max,
                           mes_filter=mes_filter,
                           total_repassado=total_repassado,
                           mes_nome=mes_nome,
                           mes_label=mes_label,
                           prev_mes=prev_mes,
                           next_mes=next_mes,
                           filter_year=filter_year,
                           filter_month=filter_month,
                           parcelados_no_mes=parcelados_no_mes)


@expenses_bp.route("/novo", methods=["GET", "POST"])
@login_required
def new_expense():
    users = User.query.order_by(User.full_name).all()
    user_cards = Card.query.filter_by(user_id=current_user.id, is_active=True).all()
    other_users = User.query.filter(User.id != current_user.id).order_by(User.full_name).all()
    if request.method == "POST":
        return _save_expense(None, users, user_cards)
    return render_template("expenses/form.html", expense=None,
                           users=users, user_cards=user_cards, other_users=other_users)


@expenses_bp.route("/<int:expense_id>/editar", methods=["GET", "POST"])
@login_required
def edit_expense(expense_id):
    e = Expense.query.get_or_404(expense_id)
    if e.payer_id != current_user.id and not current_user.is_admin:
        abort(403)
    users = User.query.order_by(User.full_name).all()
    user_cards = Card.query.filter_by(user_id=current_user.id, is_active=True).all()
    other_users = User.query.filter(User.id != current_user.id).order_by(User.full_name).all()
    if request.method == "POST":
        return _save_expense(e, users, user_cards)
    return render_template("expenses/form.html", expense=e,
                           users=users, user_cards=user_cards, other_users=other_users)


def _save_expense(expense, users, user_cards):
    desc = request.form.get("description", "").strip()
    amount = _parse_decimal(request.form.get("amount"))
    cat = request.form.get("category", "Outros").strip() or "Outros"
    notes = request.form.get("notes", "").strip()
    d_str = request.form.get("spent_at")
    share_mode = request.form.get("share_mode", "solo")
    payer_id = int(request.form.get("payer_id", current_user.id))
    kind = request.form.get("kind", "pontual")
    rec_months_raw = request.form.get("recurrence_months", "").strip()
    card_id_raw = request.form.get("card_id", "").strip()

    # Gasto com sub-gastos valorados: o valor é sempre a soma deles
    if expense is not None and kind == "recorrente":
        _soma = _soma_subgastos(expense)
        if _soma is not None and _soma > 0:
            amount = _soma

    if not desc or not amount or amount <= 0:
        flash("Descrição e valor são obrigatórios.", "danger")
        return render_template("expenses/form.html", expense=expense,
                               users=users, user_cards=user_cards)

    try:
        d = datetime.strptime(d_str, "%Y-%m-%d").date() if d_str else date.today()
    except ValueError:
        d = date.today()

    if kind not in ("pontual", "recorrente"):
        kind = "pontual"
    recurrence_months = None
    if kind == "recorrente" and rec_months_raw:
        try:
            recurrence_months = max(1, min(360, int(rec_months_raw)))
        except ValueError:
            pass

    if payer_id != current_user.id and not current_user.is_admin:
        payer_id = current_user.id

    # Cartão vinculado
    new_card_id = int(card_id_raw) if card_id_raw.isdigit() else None
    old_card_id = expense.card_id if expense else None

    if expense is None:
        expense = Expense(payer_id=payer_id)
        db.session.add(expense)
    else:
        expense.payer_id = payer_id
        ExpenseShare.query.filter_by(expense_id=expense.id).delete()

    expense.description = desc
    expense.amount = amount
    expense.category = cat
    expense.notes = notes
    expense.spent_at = d
    expense.share_mode = share_mode
    expense.kind = kind
    expense.recurrence_months = recurrence_months
    expense.card_id = new_card_id

    db.session.flush()

    # Shares
    if share_mode == "solo":
        db.session.add(ExpenseShare(expense_id=expense.id, user_id=payer_id,
                                    share_amount=amount, share_percent=Decimal("100")))
    elif share_mode == "integral":
        debtor_id = request.form.get("debtor_id")
        if not debtor_id:
            flash("Selecione o usuário devedor (modo integral).", "danger")
            db.session.rollback()
            return render_template("expenses/form.html", expense=expense,
                                   users=users, user_cards=user_cards)
        db.session.add(ExpenseShare(expense_id=expense.id, user_id=int(debtor_id),
                                    share_amount=amount, share_percent=Decimal("100")))
    elif share_mode == "split":
        total_share = Decimal("0")
        any_share = False
        for u in users:
            v = _parse_decimal(request.form.get(f"share_user_{u.id}"))
            if v and v > 0:
                db.session.add(ExpenseShare(
                    expense_id=expense.id, user_id=u.id, share_amount=v,
                    share_percent=(v / amount * 100).quantize(Decimal("0.01"))))
                total_share += v
                any_share = True
        if not any_share:
            flash("Defina pelo menos um valor de divisão.", "danger")
            db.session.rollback()
            return render_template("expenses/form.html", expense=expense,
                                   users=users, user_cards=user_cards)

    # Sincroniza gastos da casa
    shared_with_id_raw = request.form.get("household_shared_with", "").strip()
    is_household = bool(request.form.get("is_household"))

    existing_hh = HouseholdExpense.query.filter_by(expense_id=expense.id).first()
    if is_household:
        shared_with_id = int(shared_with_id_raw) if shared_with_id_raw.isdigit() else None
        if existing_hh:
            existing_hh.shared_with_id = shared_with_id
        else:
            db.session.add(HouseholdExpense(
                expense_id=expense.id,
                owner_id=current_user.id,
                shared_with_id=shared_with_id
            ))
    else:
        if existing_hh:
            db.session.delete(existing_hh)

    # Sincroniza cartão
    _sync_card_entry(expense, old_card_id)

    db.session.commit()
    flash("Gasto registrado.", "success")
    return redirect(url_for("expenses.list_expenses"))


@expenses_bp.route("/debug-faculdade")
@login_required
def debug_faculdade():
    from flask import jsonify
    if not current_user.is_admin:
        abort(403)
    exps = Expense.query.filter(
        Expense.description.ilike("%faculdade%"),
        Expense.payer_id == current_user.id
    ).all()
    result = []
    for e in exps:
        result.append({
            "id": e.id,
            "description": e.description,
            "kind": e.kind,
            "amount": float(e.amount),
            "spent_at": str(e.spent_at),
            "recurrence_months": e.recurrence_months,
            "shares": [{"user_id": s.user_id, "amount": float(s.share_amount)} for s in e.shares]
        })
    return jsonify(result)


@expenses_bp.route("/<int:expense_id>/excluir", methods=["POST"])
@login_required
def delete_expense(expense_id):
    e = Expense.query.get_or_404(expense_id)
    if e.payer_id != current_user.id and not current_user.is_admin:
        abort(403)
    # Remove vínculos antes de excluir
    HouseholdExpense.query.filter_by(expense_id=e.id).delete()
    CardEntry.query.filter_by(expense_id=e.id).delete()
    db.session.delete(e)
    db.session.commit()
    flash("Gasto removido.", "info")
    return redirect(url_for("expenses.list_expenses"))


# ─────────────────────────────────────────────────────────────
#  Subcategorias de um gasto fixo (ex.: Cartão Avulso › Presentes)
# ─────────────────────────────────────────────────────────────
@expenses_bp.route("/<int:expense_id>/subcategorias", methods=["POST"])
@login_required
def add_subcategoria(expense_id):
    from app.models import Subcategoria
    e = Expense.query.get_or_404(expense_id)
    if e.payer_id != current_user.id:
        abort(403)
    nome = (request.form.get("nome") or "").strip()[:80]
    valor = _parse_valor_sub(request.form.get("valor"))
    if request.form.get("json"):
        # Criação rápida (Evolução diária): devolve a subcategoria criada ou a já existente
        from flask import jsonify
        if not nome:
            return jsonify(ok=False, erro="Informe o nome da subcategoria."), 400
        existente = Subcategoria.query.filter(Subcategoria.expense_id == e.id,
                                              db.func.lower(Subcategoria.nome) == nome.lower()).first()
        if existente:
            return jsonify(ok=True, id=existente.id, nome=existente.nome, existia=True)
        sub = Subcategoria(user_id=current_user.id, expense_id=e.id, nome=nome, valor=valor)
        db.session.add(sub)
        db.session.flush()
        db.session.refresh(e)
        _recalcular_pelos_subgastos(e)
        db.session.commit()
        return jsonify(ok=True, id=sub.id, nome=sub.nome, existia=False)
    if not nome:
        flash("Informe o nome da subcategoria.", "danger")
    elif Subcategoria.query.filter(Subcategoria.expense_id == e.id,
                                   db.func.lower(Subcategoria.nome) == nome.lower()).first():
        flash(f"“{nome}” já existe em {e.description}.", "warning")
    else:
        db.session.add(Subcategoria(user_id=current_user.id, expense_id=e.id, nome=nome, valor=valor))
        db.session.flush()
        db.session.refresh(e)
        novo = _recalcular_pelos_subgastos(e)
        db.session.commit()
        msg = f"Sub-gasto “{e.description} › {nome}” criado."
        if novo is not None:
            msg += f" Orçado de {e.description} agora é R$ {novo:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + "."
        flash(msg, "success")
    return redirect(url_for("expenses.edit_expense", expense_id=e.id) + "#subcategorias")


def _parse_valor_sub(raw):
    """Aceita '1.234,56', '1234,56' ou '1234.56'. Vazio → None."""
    raw = (raw or "").strip().replace("R$", "").strip()
    if not raw:
        return None
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        v = Decimal(raw).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None
    return v if v >= 0 else None


@expenses_bp.route("/subcategorias/<int:sub_id>/valor", methods=["POST"])
@login_required
def update_subcategoria_valor(sub_id):
    from app.models import Subcategoria
    sub = Subcategoria.query.get_or_404(sub_id)
    if sub.user_id != current_user.id:
        abort(403)
    sub.valor = _parse_valor_sub(request.form.get("valor"))
    novo_nome = (request.form.get("nome") or "").strip()[:80]
    if novo_nome and novo_nome != sub.nome:
        if not Subcategoria.query.filter(Subcategoria.expense_id == sub.expense_id,
                                         Subcategoria.id != sub.id,
                                         db.func.lower(Subcategoria.nome) == novo_nome.lower()).first():
            sub.nome = novo_nome
    e = sub.expense
    db.session.flush()
    db.session.refresh(e)
    _recalcular_pelos_subgastos(e)
    db.session.commit()
    flash(f"Sub-gasto “{sub.nome}” atualizado.", "success")
    return redirect(url_for("expenses.edit_expense", expense_id=e.id) + "#subcategorias")


@expenses_bp.route("/subcategorias/<int:sub_id>/excluir", methods=["POST"])
@login_required
def delete_subcategoria(sub_id):
    from app.models import Subcategoria, CardEntry, MerchantRule
    sub = Subcategoria.query.get_or_404(sub_id)
    if sub.user_id != current_user.id:
        abort(403)
    exp_id, nome = sub.expense_id, sub.nome
    # Os lançamentos continuam no gasto-pai; só perdem a subcategoria
    n = CardEntry.query.filter_by(subcategoria_id=sub.id).update({"subcategoria_id": None})
    MerchantRule.query.filter_by(subcategoria_id=sub.id).update({"subcategoria_id": None})
    db.session.delete(sub)
    db.session.flush()
    _e = Expense.query.get(exp_id)
    if _e:
        db.session.refresh(_e)
        _recalcular_pelos_subgastos(_e)
    db.session.commit()
    flash(f"Subcategoria “{nome}” excluída"
          + (f" — {n} lançamento(s) voltaram para o gasto principal." if n else "."), "info")
    return redirect(url_for("expenses.edit_expense", expense_id=exp_id) + "#subcategorias")
