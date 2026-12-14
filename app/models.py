from datetime import datetime, date
from flask_login import UserMixin
from sqlalchemy import func
from app import db


class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    photo = db.Column(db.Text, nullable=True)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    incomes = db.relationship("Income", backref="user", lazy="dynamic", cascade="all, delete-orphan")
    expenses = db.relationship("Expense", backref="payer", lazy="dynamic",
                               foreign_keys="Expense.payer_id", cascade="all, delete-orphan")

    @property
    def photo_url(self):
        if self.photo:
            return self.photo
        return "/static/img/default-avatar.svg"


class Income(db.Model):
    __tablename__ = "incomes"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    description = db.Column(db.String(160), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    received_at = db.Column(db.Date, nullable=False, default=date.today)
    is_recurring = db.Column(db.Boolean, default=False)
    category = db.Column(db.String(60), default="Salário")
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Expense(db.Model):
    __tablename__ = "expenses"
    id = db.Column(db.Integer, primary_key=True)
    payer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    description = db.Column(db.String(160), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    spent_at = db.Column(db.Date, nullable=False, default=date.today)
    category = db.Column(db.String(60), default="Outros")
    notes = db.Column(db.Text)
    share_mode = db.Column(db.String(20), default="solo")
    kind = db.Column(db.String(20), default="pontual")
    recurrence_months = db.Column(db.Integer, nullable=True)
    card_id = db.Column(db.Integer, db.ForeignKey("cards.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    shares = db.relationship("ExpenseShare", backref="expense", lazy="joined",
                             cascade="all, delete-orphan")
    card = db.relationship("Card", foreign_keys=[card_id], backref="linked_expenses")

    def is_active_on(self, year, month):
        if self.kind == "pontual":
            return self.spent_at.year == year and self.spent_at.month == month
        start = self.spent_at
        target_first = date(year, month, 1)
        if target_first < date(start.year, start.month, 1):
            return False
        months_diff = (year - start.year) * 12 + (month - start.month)
        if self.recurrence_months is None:
            return True
        return 0 <= months_diff < self.recurrence_months

    def parcel_label(self, year, month):
        if self.kind != "recorrente" or self.recurrence_months is None:
            return None
        months_diff = (year - self.spent_at.year) * 12 + (month - self.spent_at.month)
        return f"{months_diff + 1}/{self.recurrence_months}"


class ExpenseShare(db.Model):
    __tablename__ = "expense_shares"
    id = db.Column(db.Integer, primary_key=True)
    expense_id = db.Column(db.Integer, db.ForeignKey("expenses.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    share_amount = db.Column(db.Numeric(12, 2), nullable=False)
    share_percent = db.Column(db.Numeric(5, 2))

    user = db.relationship("User", backref="expense_shares")


class Project(db.Model):
    __tablename__ = "projects"
    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.Text)
    target_amount = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    deadline = db.Column(db.Date, nullable=True)
    monthly_auto = db.Column(db.Numeric(12, 2), default=0)
    auto_day = db.Column(db.Integer, default=1)
    is_completed = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    owner = db.relationship("User", foreign_keys=[owner_id], backref="owned_projects")
    members = db.relationship("ProjectMember", backref="project", lazy="joined",
                              cascade="all, delete-orphan")
    contributions = db.relationship("Contribution", backref="project", lazy="dynamic",
                                    cascade="all, delete-orphan")
    subprojects = db.relationship("SubProject", backref="project", lazy="joined",
                                  cascade="all, delete-orphan",
                                  order_by="SubProject.created_at")

    @property
    def computed_target(self):
        if self.subprojects:
            return sum(float(s.target_amount or 0) for s in self.subprojects)
        return float(self.target_amount or 0)

    @property
    def total_raised(self):
        result = db.session.query(func.coalesce(func.sum(Contribution.amount), 0))            .filter_by(project_id=self.id).scalar()
        return float(result or 0)

    @property
    def progress_percent(self):
        target = self.computed_target
        if target <= 0:
            return 0
        pct = (self.total_raised / target) * 100
        return min(round(pct, 1), 100)

    @property
    def remaining(self):
        return max(self.computed_target - self.total_raised, 0)

    def member_ids(self):
        return [m.user_id for m in self.members]


class SubProject(db.Model):
    __tablename__ = "subprojects"
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.Text)
    target_amount = db.Column(db.Numeric(12, 2), nullable=False)
    order_index = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def allocated_from_parent(self):
        if not self.project:
            return 0
        subs = sorted(self.project.subprojects, key=lambda s: (s.order_index or 0, s.id))
        raised = self.project.total_raised
        cumulative = 0
        for s in subs:
            if s.id == self.id:
                return min(raised - cumulative, float(s.target_amount or 0)) if raised > cumulative else 0
            cumulative += float(s.target_amount or 0)
        return 0

    @property
    def progress_percent(self):
        target = float(self.target_amount or 0)
        if target <= 0:
            return 0
        pct = (self.allocated_from_parent / target) * 100
        return min(round(pct, 1), 100)


class ProjectMember(db.Model):
    __tablename__ = "project_members"
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    monthly_share = db.Column(db.Numeric(12, 2), default=0)
    joined_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", backref="project_memberships")


class Contribution(db.Model):
    __tablename__ = "contributions"
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    contributed_at = db.Column(db.Date, default=date.today)
    note = db.Column(db.String(200))
    is_auto = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", backref="contributions")


class AutoTransfer(db.Model):
    __tablename__ = "auto_transfers"
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    year = db.Column(db.Integer, nullable=False)
    month = db.Column(db.Integer, nullable=False)
    executed_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (db.UniqueConstraint("project_id", "year", "month"),)


class Investment(db.Model):
    __tablename__ = "investments"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    description = db.Column(db.String(160), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    current_value = db.Column(db.Numeric(12, 2), nullable=True)
    invested_at = db.Column(db.Date, nullable=False, default=date.today)
    category = db.Column(db.String(60), default="Renda Fixa")
    objective = db.Column(db.String(120), nullable=False)
    institution = db.Column(db.String(120))
    notes = db.Column(db.Text)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", backref="investments")

    @property
    def gain_loss(self):
        if self.current_value is None:
            return 0
        return float(self.current_value) - float(self.amount)

    @property
    def gain_loss_pct(self):
        amt = float(self.amount)
        if amt == 0 or self.current_value is None:
            return 0
        return ((float(self.current_value) - amt) / amt) * 100


class Card(db.Model):
    __tablename__ = "cards"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    last_digits = db.Column(db.String(4))
    limit_amount = db.Column(db.Numeric(12, 2), default=0)
    closing_day = db.Column(db.Integer)
    due_day = db.Column(db.Integer)
    color = db.Column(db.String(20), default="#6b8db5")
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", backref="cards")
    entries = db.relationship("CardEntry", backref="card", lazy="dynamic",
                              cascade="all, delete-orphan")

    @property
    def total_entries(self):
        try:
            from sqlalchemy import func as _func
            result = db.session.query(
                _func.coalesce(_func.sum(CardEntry.amount), 0)
            ).filter(CardEntry.card_id == self.id).scalar()
            return float(result or 0)
        except Exception:
            return 0.0

    @property
    def available(self):
        return max(float(self.limit_amount or 0) - self.total_entries, 0)

    @property
    def usage_percent(self):
        lim = float(self.limit_amount or 0)
        if lim <= 0:
            return 0
        return min(round(self.total_entries / lim * 100, 1), 100)


class CardEntry(db.Model):
    __tablename__ = "card_entries"
    id = db.Column(db.Integer, primary_key=True)
    card_id = db.Column(db.Integer, db.ForeignKey("cards.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    description = db.Column(db.String(160), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    entry_date = db.Column(db.Date, nullable=False, default=date.today)
    expense_id = db.Column(db.Integer, db.ForeignKey("expenses.id"), nullable=True)
    category = db.Column(db.String(60), default="Outros")
    kind = db.Column(db.String(20), default="pontual")
    installments = db.Column(db.Integer, default=1)
    installment_no = db.Column(db.Integer, default=1)
    status = db.Column(db.String(20), default="ativo")
    batch_id = db.Column(db.String(64), nullable=True)
    billing_month = db.Column(db.String(7), nullable=True)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Subcategoria opcional do gasto vinculado (ex.: Cartão Avulso › Presentes)
    subcategoria_id = db.Column(db.Integer, db.ForeignKey("subcategorias.id", ondelete="SET NULL"), nullable=True)
    subcategoria = db.relationship("Subcategoria", foreign_keys=[subcategoria_id])
    # ID da transação na Pluggy (Open Finance) — evita importar a mesma compra duas vezes
    pluggy_tx_id = db.Column(db.String(64), nullable=True, index=True)
    # De onde veio o lançamento quando não foi digitado/importado: "carteira" = notificação
    # da Carteira do Google (fica "aguardando Open Finance" até a Pluggy confirmar)
    origem = db.Column(db.String(20), nullable=True)

    user = db.relationship("User", backref="user_card_entries")
    expense = db.relationship("Expense", backref="expense_card_entries")


class HouseholdExpense(db.Model):
    __tablename__ = "household_expenses"
    id = db.Column(db.Integer, primary_key=True)
    expense_id = db.Column(db.Integer, db.ForeignKey("expenses.id"), nullable=False, unique=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    shared_with_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    show_on_dashboard = db.Column(db.Boolean, default=True, nullable=False)
    display_order     = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    expense = db.relationship("Expense", backref=db.backref("household", uselist=False))
    owner = db.relationship("User", foreign_keys=[owner_id], backref="household_owned")
    shared_with = db.relationship("User", foreign_keys=[shared_with_id], backref="household_shared")


class CashflowOverride(db.Model):
    __tablename__ = "cashflow_overrides"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    year = db.Column(db.Integer, nullable=False)
    month = db.Column(db.Integer, nullable=False)
    net_override = db.Column(db.Numeric(12, 2), nullable=True)
    cumulative_override = db.Column(db.Numeric(12, 2), nullable=True)
    income_recurring_override = db.Column(db.Numeric(12, 2), nullable=True)
    income_eventual_override = db.Column(db.Numeric(12, 2), nullable=True)
    fixed_override = db.Column(db.Numeric(12, 2), nullable=True)
    eventual_override = db.Column(db.Numeric(12, 2), nullable=True)

    user = db.relationship("User", backref="cashflow_overrides")
    __table_args__ = (db.UniqueConstraint("user_id", "year", "month"),)


class CardMonthHistory(db.Model):
    __tablename__ = "card_month_history"
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    card_id       = db.Column(db.Integer, db.ForeignKey("cards.id"), nullable=True)
    billing_month = db.Column(db.String(7), nullable=False)
    snapshot      = db.Column(db.Text, nullable=True)
    total_geral   = db.Column(db.Numeric(12, 2), default=0)
    entry_count   = db.Column(db.Integer, default=0)
    created_at    = db.Column(db.DateTime, default=db.func.now())

    user = db.relationship("User", backref="card_histories")
    card = db.relationship("Card", backref="month_histories")
    __table_args__ = (db.UniqueConstraint("user_id", "card_id", "billing_month"),)


class MerchantRule(db.Model):
    __tablename__ = "merchant_rules"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    keyword    = db.Column(db.String(120), nullable=False)
    category   = db.Column(db.String(80),  nullable=False)
    expense_id = db.Column(db.Integer, db.ForeignKey("expenses.id"), nullable=True)
    subcategoria_id = db.Column(db.Integer, db.ForeignKey("subcategorias.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=db.func.now())

    user    = db.relationship("User",    backref="user_merchant_rules")
    expense = db.relationship("Expense", backref="expense_merchant_rules")
    __table_args__ = (db.UniqueConstraint("user_id", "keyword"),)


class PaymentPlan(db.Model):
    __tablename__ = "payment_plans"
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    mes_ref       = db.Column(db.String(7), nullable=False, default="")
    saldo_inicial   = db.Column(db.Numeric(12, 2), default=0)
    valor_recebido  = db.Column(db.Numeric(12, 2), default=0)  # ex: valor recebido de outro membro
    updated_at    = db.Column(db.DateTime, default=db.func.now(), onupdate=db.func.now())
    user  = db.relationship("User", backref="payment_plans")
    items = db.relationship("PaymentItem", backref="plan", cascade="all, delete-orphan")
    __table_args__ = (db.UniqueConstraint("user_id", "mes_ref"),)


class PaymentItem(db.Model):
    __tablename__ = "payment_items"
    id          = db.Column(db.Integer, primary_key=True)
    plan_id     = db.Column(db.Integer, db.ForeignKey("payment_plans.id"), nullable=False)
    description = db.Column(db.String(200), nullable=False)
    amount      = db.Column(db.Numeric(12, 2), nullable=False)
    expense_id  = db.Column(db.Integer, db.ForeignKey("expenses.id"), nullable=True)
    is_paid     = db.Column(db.Boolean, default=False)
    due_date    = db.Column(db.Date, nullable=True)
    created_at  = db.Column(db.DateTime, default=db.func.now())
    expense = db.relationship("Expense", backref="payment_items")


class PaymentCardStatus(db.Model):
    __tablename__ = "payment_card_status"
    id              = db.Column(db.Integer, primary_key=True)
    plan_id         = db.Column(db.Integer, db.ForeignKey("payment_plans.id"), nullable=False)
    card_id         = db.Column(db.Integer, db.ForeignKey("cards.id"), nullable=False)
    is_paid         = db.Column(db.Boolean, default=False)
    due_date        = db.Column(db.Date, nullable=True)
    amount_override = db.Column(db.Numeric(12, 2), nullable=True)
    __table_args__ = (db.UniqueConstraint("plan_id", "card_id"),)
    card = db.relationship("Card", backref="payment_status")


class ClosedMonth(db.Model):
    __tablename__ = "closed_months"
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    billing_month = db.Column(db.String(7), nullable=False)
    closed_at     = db.Column(db.DateTime, default=db.func.now())
    # Data real em que a fatura fechou: compras desse dia em diante vão
    # para a fatura seguinte (ver utils.ajustar_fatura_por_fechamento)
    fechou_em     = db.Column(db.Date, nullable=True)
    __table_args__ = (db.UniqueConstraint("user_id", "billing_month"),)
    user = db.relationship("User", backref="closed_months")


class PlannedInstallment(db.Model):
    """Parcela futura planejada — gerada automaticamente no import, editável pelo usuário."""
    __tablename__ = "planned_installments"
    id              = db.Column(db.Integer, primary_key=True)
    user_id         = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    card_id         = db.Column(db.Integer, db.ForeignKey("cards.id"), nullable=True)
    description     = db.Column(db.String(200), nullable=False)
    amount          = db.Column(db.Numeric(12, 2), nullable=False)
    installment_no  = db.Column(db.Integer, nullable=False)
    installments    = db.Column(db.Integer, nullable=False)
    billing_month   = db.Column(db.String(7), nullable=False)
    expense_id      = db.Column(db.Integer, db.ForeignKey("expenses.id"), nullable=True)
    origin_entry_id = db.Column(db.Integer, db.ForeignKey("card_entries.id", ondelete="SET NULL"), nullable=True)
    created_at      = db.Column(db.DateTime, default=db.func.now())
    user    = db.relationship("User", backref="user_planned_installments")
    card    = db.relationship("Card", backref="card_planned_installments")
    expense = db.relationship("Expense", backref="expense_planned_installments")


class PlannedInstallmentDeletion(db.Model):
    """Registro de exclusão intencional — impede recriar parcela no mesmo mês."""
    __tablename__ = "planned_installment_deletions"
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    card_id       = db.Column(db.Integer, nullable=True)
    description   = db.Column(db.String(200), nullable=False)
    billing_month = db.Column(db.String(7), nullable=False)   # YYYY-MM
    deleted_at    = db.Column(db.DateTime, default=db.func.now())
    __table_args__ = (db.UniqueConstraint("user_id", "card_id", "description", "billing_month"),)
    user = db.relationship("User", backref="planned_deletions")


class PaymentDefault(db.Model):
    """Gastos selecionados pelo usuário para aparecer todo mês nos Pagamentos."""
    __tablename__ = "payment_defaults"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    expense_id = db.Column(db.Integer, db.ForeignKey("expenses.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=db.func.now())
    __table_args__ = (db.UniqueConstraint("user_id", "expense_id"),)
    user    = db.relationship("User", backref="payment_defaults")
    expense = db.relationship("Expense", backref="payment_defaults")


class AndamentoAlertaEstado(db.Model):
    """Última leitura do agente para cada gasto do Andamento (dentro/fora da faixa)."""
    __tablename__ = "andamento_alerta_estado"
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    expense_id    = db.Column(db.Integer, db.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False)
    billing_month = db.Column(db.String(7), nullable=False)
    status        = db.Column(db.String(10), nullable=False)   # 'dentro' | 'fora'
    pct           = db.Column(db.Float)
    updated_at    = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("user_id", "expense_id", "billing_month"),)


class Notificacao(db.Model):
    """Avisos exibidos no sininho do app."""
    __tablename__ = "notificacoes"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    titulo     = db.Column(db.String(200), nullable=False)
    mensagem   = db.Column(db.Text)
    link       = db.Column(db.String(300))
    lida       = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    push_status = db.Column(db.String(300))   # resultado do envio ao celular


class AgenteExecucao(db.Model):
    """Trava de 1 execução por dia (evita duplicar com vários workers)."""
    __tablename__ = "agente_execucoes"
    id         = db.Column(db.Integer, primary_key=True)
    job        = db.Column(db.String(50), nullable=False)
    run_date   = db.Column(db.Date, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("job", "run_date"),)


class AppConfig(db.Model):
    """Configurações internas do app (ex.: chave VAPID das notificações push)."""
    __tablename__ = "app_config"
    key   = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.Text, nullable=False)


class PushInscricao(db.Model):
    """Aparelho (celular/navegador) inscrito para receber notificações push."""
    __tablename__ = "push_inscricoes"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    endpoint   = db.Column(db.Text, nullable=False, unique=True)
    p256dh     = db.Column(db.String(200), nullable=False)
    auth       = db.Column(db.String(100), nullable=False)
    aparelho   = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    ultimo_ok_em = db.Column(db.DateTime)
    ultimo_erro  = db.Column(db.String(300))
    ultimo_erro_em = db.Column(db.DateTime)
    expirado_em  = db.Column(db.DateTime)
    instalado    = db.Column(db.Boolean)    # aberto como app instalado (não pelo navegador)   # navegador cancelou (404/410): não recebe mais


class AndamentoDiario(db.Model):
    """Foto diária de cada gasto do Andamento (para o resumo e a evolução)."""
    __tablename__ = "andamento_diario"
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expense_id    = db.Column(db.Integer, db.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False)
    billing_month = db.Column(db.String(7), nullable=False)
    dia           = db.Column(db.Date, nullable=False)
    planned       = db.Column(db.Float)
    spent         = db.Column(db.Float)
    pct           = db.Column(db.Float)
    pct_ideal     = db.Column(db.Float)
    __table_args__ = (db.UniqueConstraint("user_id", "expense_id", "dia"),)


class Subcategoria(db.Model):
    """
    Subcategoria de um gasto fixo (ex.: "Cartão Avulso › Presentes em geral").
    O lançamento continua vinculado ao gasto-pai (expense_id), então todas as
    somas do gasto incluem automaticamente as subcategorias.
    """
    __tablename__ = "subcategorias"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    expense_id = db.Column(db.Integer, db.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False, index=True)
    nome       = db.Column(db.String(80), nullable=False)
    # Valor orçado do sub-gasto (opcional). Quando algum sub-gasto tem valor,
    # o valor do gasto-pai passa a ser a soma deles (ex.: Assinaturas =
    # Anthropic + Cabeleireiro + Seguro).
    valor      = db.Column(db.Numeric(12, 2), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("expense_id", "nome"),)

    expense = db.relationship(
        "Expense",
        backref=db.backref("subcategorias", order_by="Subcategoria.nome",
                           cascade="all, delete-orphan"))


class MetaParte(db.Model):
    """
    Divisão do ciclo (dia 16 → dia 16) em 1 a 5 partes iguais, com meta de
    gasto em R$ para cada parte, por gasto do Andamento. Vale para todo ciclo.
    """
    __tablename__ = "metas_partes"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    expense_id = db.Column(db.Integer, db.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False)
    n_partes   = db.Column(db.Integer, nullable=False)
    metas      = db.Column(db.Text, nullable=False)      # JSON: [300.0, 300.0, ...]
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("user_id", "expense_id"),)

    def lista_metas(self):
        import json
        try:
            v = [float(x) for x in json.loads(self.metas or "[]")]
        except Exception:
            v = []
        return (v + [0.0] * self.n_partes)[: self.n_partes]


# ── Open Finance (Pluggy / Meu Pluggy) ──
class PluggyItem(db.Model):
    """Uma conexão de banco feita pelo widget Pluggy Connect (um item por banco)."""
    __tablename__ = "pluggy_items"
    id             = db.Column(db.Integer, primary_key=True)
    user_id        = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    item_id        = db.Column(db.String(64), unique=True, nullable=False)
    connector_name = db.Column(db.String(120))
    status         = db.Column(db.String(40))
    last_sync_at   = db.Column(db.DateTime, nullable=True)
    last_error     = db.Column(db.Text, nullable=True)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)

    user     = db.relationship("User", backref="pluggy_items")
    accounts = db.relationship("PluggyAccountLink", backref="item",
                               cascade="all, delete-orphan", order_by="PluggyAccountLink.id")


class PluggyAccountLink(db.Model):
    """Liga um cartão de crédito da Pluggy a um Card do app."""
    __tablename__ = "pluggy_account_links"
    id             = db.Column(db.Integer, primary_key=True)
    user_id        = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    pluggy_item_id = db.Column(db.Integer, db.ForeignKey("pluggy_items.id", ondelete="CASCADE"), nullable=False)
    account_id     = db.Column(db.String(64), unique=True, nullable=False)
    account_name   = db.Column(db.String(160))
    number_last4   = db.Column(db.String(4))
    card_id        = db.Column(db.Integer, db.ForeignKey("cards.id", ondelete="SET NULL"), nullable=True)
    # Só importa compras a partir desta data (evita duplicar o que já veio por PDF)
    sync_from      = db.Column(db.Date, nullable=True)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)

    card = db.relationship("Card", backref="pluggy_links")


# ── Planejamento (análises com IA) ──
class PlanejamentoPerfil(db.Model):
    """Dados que o app não tem sozinho e que alimentam as análises de Planejamento."""
    __tablename__ = "planejamento_perfil"
    id                 = db.Column(db.Integer, primary_key=True)
    user_id            = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                                   nullable=False, unique=True)
    capital_disponivel = db.Column(db.Numeric(12, 2), default=0)
    horas_semana       = db.Column(db.Integer, default=0)
    pessoas_domicilio  = db.Column(db.Integer, default=4)
    pagamento_extra    = db.Column(db.Numeric(12, 2), default=0)   # extra mensal p/ dívidas
    renda_override     = db.Column(db.Numeric(12, 2), nullable=True)
    fixas_override     = db.Column(db.Numeric(12, 2), nullable=True)
    gatilho_gasto      = db.Column(db.Text)
    contexto           = db.Column(db.Text)   # profissão, habilidades, objetivos
    updated_at         = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Divida(db.Model):
    """Dívida para o Motor de Eliminação de Dívidas (taxa em % ao mês)."""
    __tablename__ = "dividas"
    id               = db.Column(db.Integer, primary_key=True)
    user_id          = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                                 nullable=False, index=True)
    nome             = db.Column(db.String(120), nullable=False)
    saldo            = db.Column(db.Numeric(12, 2), nullable=False)
    taxa_mensal      = db.Column(db.Numeric(6, 3), nullable=False, default=0)
    pagamento_minimo = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    ativa            = db.Column(db.Boolean, default=True, nullable=False)
    # Empréstimo que já está no menu Gastos (gasto recorrente com prazo)
    expense_id       = db.Column(db.Integer, db.ForeignKey("expenses.id", ondelete="SET NULL"), nullable=True)
    saldo_manual     = db.Column(db.Boolean, default=False, nullable=False)  # True = não recalcula
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)

    expense = db.relationship("Expense", foreign_keys=[expense_id])


class PlanejamentoAnalise(db.Model):
    """Resultado de uma análise de IA (roda em segundo plano)."""
    __tablename__ = "planejamento_analises"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    modulo     = db.Column(db.String(30), nullable=False)   # receitas|dividas|vazamentos|orcamento
    status     = db.Column(db.String(20), default="processando")  # processando|ok|erro
    entrada    = db.Column(db.Text)     # JSON enviado à IA
    resultado  = db.Column(db.Text)     # markdown
    provedor   = db.Column(db.String(60))
    erro       = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    finished_at = db.Column(db.DateTime, nullable=True)


class FaturaReparoLog(db.Model):
    """Backup dos billing_month antes de uma correção em massa (permite desfazer)."""
    __tablename__ = "fatura_reparo_log"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    card_id    = db.Column(db.Integer, nullable=True)
    descricao  = db.Column(db.String(200))
    dados      = db.Column(db.Text)       # JSON [{id, de, para}]
    desfeito   = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# ── Carteira do Google (notificações de compra por aproximação) ──
class CarteiraConfig(db.Model):
    """Token do webhook e mapeamento final do cartão na Carteira → cartão do app."""
    __tablename__ = "carteira_config"
    id               = db.Column(db.Integer, primary_key=True)
    user_id          = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                                 nullable=False, unique=True)
    token            = db.Column(db.String(64), unique=True, nullable=False, index=True)
    cartao_padrao_id = db.Column(db.Integer, db.ForeignKey("cards.id", ondelete="SET NULL"), nullable=True)
    # JSON {"1234": card_id} — o final mostrado na Carteira é o do cartão virtual (token),
    # normalmente diferente do final impresso no cartão físico
    mapa_finais      = db.Column(db.Text, default="{}")
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)

    cartao_padrao = db.relationship("Card", foreign_keys=[cartao_padrao_id])


class CarteiraNotificacao(db.Model):
    """Registro de cada notificação recebida (para conferir o que foi lido)."""
    __tablename__ = "carteira_notificacoes"
    id          = db.Column(db.Integer, primary_key=True)
    user_id     = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    titulo      = db.Column(db.String(300))
    texto       = db.Column(db.Text)
    app_origem  = db.Column(db.String(120))
    hash        = db.Column(db.String(64), index=True)
    valor       = db.Column(db.Numeric(12, 2), nullable=True)
    loja        = db.Column(db.String(160))
    final       = db.Column(db.String(4))
    # lancado | aguardando_cartao | ignorada | duplicada | erro
    resultado   = db.Column(db.String(30))
    detalhe     = db.Column(db.String(300))
    entry_id    = db.Column(db.Integer, db.ForeignKey("card_entries.id", ondelete="SET NULL"), nullable=True)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)

    entry = db.relationship("CardEntry")


# ── Salário do mês (valor recebido + consignados descontados em folha) ──
class SalarioMes(db.Model):
    """
    Salário calculado de um mês: valor que caiu na conta + empréstimos consignados
    do mês (descontados em folha). O resultado substitui, SÓ naquele mês, o valor
    da renda fixa escolhida (income_id).
    """
    __tablename__ = "salarios_mes"
    id                = db.Column(db.Integer, primary_key=True)
    user_id           = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                                  nullable=False, index=True)
    mes_ref           = db.Column(db.String(7), nullable=False)        # YYYY-MM
    income_id         = db.Column(db.Integer, db.ForeignKey("incomes.id", ondelete="CASCADE"),
                                  nullable=False)
    valor_informado   = db.Column(db.Numeric(12, 2), nullable=False)   # o que caiu na conta
    consignados_total = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    valor_entrada     = db.Column(db.Numeric(12, 2), nullable=False)   # informado + consignados
    detalhe           = db.Column(db.Text)   # JSON [{expense_id, descricao, valor}]
    updated_at        = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("user_id", "mes_ref", "income_id"),)

    income = db.relationship("Income")

    def itens(self):
        import json
        try:
            return json.loads(self.detalhe or "[]")
        except Exception:
            return []


class FluxoExclusao(db.Model):
    """
    Item tirado do Fluxo de Caixa só num mês (renda ou gasto pontualmente excluído).
    tipo: income | expense | excedente (chave do gasto do cartão) | parcelado
    """
    __tablename__ = "fluxo_exclusoes"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    year       = db.Column(db.Integer, nullable=False)
    month      = db.Column(db.Integer, nullable=False)
    tipo       = db.Column(db.String(20), nullable=False)
    ref        = db.Column(db.String(200), nullable=False)
    descricao  = db.Column(db.String(250))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint("user_id", "year", "month", "tipo", "ref"),)


# ── Plano de liquidação dos consignados (acompanhamento mês a mês) ──
class PlanoLiquidacao(db.Model):
    """
    Estado do acompanhamento do plano de liquidação (menu Planejamento → Plano de liquidação).
    estado = JSON {v, catchup, op97, realized{YYYY-MM:{antec}}, params[{id,bal,parc,rate}]}.
    O cronograma é recalculado no navegador a partir deste estado.
    """
    __tablename__ = "plano_liquidacao"
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"),
                           nullable=False, unique=True)
    estado     = db.Column(db.Text, nullable=False, default="{}")
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ── DDC (Documento Descritivo de Crédito) importado do banco ──
class DdcContrato(db.Model):
    """
    Último DDC do BB importado para um empréstimo (menu Consignados → Importar DDC).
    Guarda a posição do banco: taxa do contrato, parcelas em ser e o valor atualizado
    (presente) de cada uma, usado para conferir e calibrar a regra de antecipação do app.
    """
    __tablename__ = "ddc_contratos"
    id          = db.Column(db.Integer, primary_key=True)
    user_id     = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expense_id  = db.Column(db.Integer, db.ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False, index=True)
    contrato    = db.Column(db.String(30))
    posicao     = db.Column(db.Date, nullable=False)
    dados       = db.Column(db.Text, nullable=False)     # JSON de app.ddc_bb.ler_ddc
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)


# ── Investimentos (Open Finance / Pluggy) ──
class PluggyInvestimento(db.Model):
    """Posição de um investimento vinda da Pluggy (GET /investments), atualizada a cada sincronização."""
    __tablename__ = "pluggy_investimentos"
    id             = db.Column(db.Integer, primary_key=True)
    user_id        = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    pluggy_item_id = db.Column(db.Integer, db.ForeignKey("pluggy_items.id", ondelete="CASCADE"), nullable=False)
    investment_id  = db.Column(db.String(64), unique=True, nullable=False)
    nome           = db.Column(db.String(200))
    tipo           = db.Column(db.String(40))       # FIXED_INCOME, MUTUAL_FUND, SECURITY, EQUITY, ETF, COE, OTHER
    subtipo        = db.Column(db.String(60))
    instituicao    = db.Column(db.String(120))
    saldo          = db.Column(db.Numeric(14, 2))  # líquido (balance)
    bruto          = db.Column(db.Numeric(14, 2))  # amount
    aplicado       = db.Column(db.Numeric(14, 2))  # amountOriginal
    rendimento     = db.Column(db.Numeric(14, 2))  # amountProfit
    impostos       = db.Column(db.Numeric(14, 2))
    taxa_txt       = db.Column(db.String(80))
    vencimento     = db.Column(db.Date)
    rent_mes       = db.Column(db.Float)
    rent_12m       = db.Column(db.Float)
    status         = db.Column(db.String(20))
    atualizado_em  = db.Column(db.DateTime, default=datetime.utcnow)


class InvestimentoSaldoDia(db.Model):
    """Total investido do usuário por dia (histórico para o gráfico de evolução)."""
    __tablename__ = "investimento_saldo_dia"
    id      = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    data    = db.Column(db.Date, nullable=False)
    total   = db.Column(db.Numeric(14, 2), nullable=False)
    __table_args__ = (db.UniqueConstraint("user_id", "data", name="uq_invest_saldo_dia"),)


class InvestimentoCronogramaCfg(db.Model):
    """Saldo de partida do cronograma de uso do dinheiro investido (um por usuário)."""
    __tablename__ = "investimento_cronograma_cfg"
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)
    saldo_inicial = db.Column(db.Numeric(14, 2), nullable=False, default=0)
    atualizado_em = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class InvestimentoUso(db.Model):
    """Lançamento do cronograma de uso do dinheiro investido: um gasto planejado que, quando executado,
    baixa o saldo disponível do cronograma."""
    __tablename__ = "investimento_usos"
    id              = db.Column(db.Integer, primary_key=True)
    user_id         = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    data            = db.Column(db.Date, nullable=False)              # data planejada
    descricao       = db.Column(db.String(200), nullable=False)
    valor_planejado = db.Column(db.Numeric(14, 2), nullable=False)
    credito         = db.Column(db.Boolean, nullable=False, default=False)  # True = entrada (soma ao saldo)
    executado       = db.Column(db.Boolean, nullable=False, default=False)
    valor_executado = db.Column(db.Numeric(14, 2))                    # quanto saiu de fato (vazio = igual ao planejado)
    data_execucao   = db.Column(db.Date)
    # Quando foi marcado como executado/recebido. Se for antes da última atualização do saldo
    # de partida (ou vazio = marcado antes deste campo existir), já está contido nele.
    marcado_em      = db.Column(db.DateTime)
    obs             = db.Column(db.String(300))
    criado_em       = db.Column(db.DateTime, default=datetime.utcnow)
