from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from flask import (Blueprint, render_template, redirect, url_for, flash, request,
                   abort, jsonify, current_app)
from flask_login import login_required, current_user

from app import db
from app.models import PlanejamentoPerfil, Divida, PlanejamentoAnalise
from app import planejamento_ia as pia

planejamento_bp = Blueprint("planejamento", __name__)


def _dec(s, default=None):
    if s is None or str(s).strip() == "":
        return default
    s = str(s).strip().replace("R$", "").replace(" ", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return Decimal(s)
    except (InvalidOperation, ValueError):
        return default


def _int(s, default=0):
    try:
        return int(str(s).strip())
    except Exception:
        return default


def _perfil():
    p = PlanejamentoPerfil.query.filter_by(user_id=current_user.id).first()
    if not p:
        p = PlanejamentoPerfil(user_id=current_user.id)
        db.session.add(p)
        db.session.commit()
    return p


def _expirar_travadas():
    """Análises que ficaram 'processando' por mais de 10 min (ex.: deploy no meio) viram erro."""
    lim = datetime.utcnow() - timedelta(minutes=10)
    travadas = PlanejamentoAnalise.query.filter(
        PlanejamentoAnalise.user_id == current_user.id,
        PlanejamentoAnalise.status == "processando",
        PlanejamentoAnalise.created_at < lim).all()
    for a in travadas:
        a.status, a.erro = "erro", "A análise foi interrompida (o app reiniciou). Rode de novo."
    if travadas:
        db.session.commit()


@planejamento_bp.route("/")
@login_required
def index():
    _expirar_travadas()
    p = _perfil()
    rg = pia.resumo_renda_gastos(current_user.id)
    ultimas = {}
    for m in pia.MODULOS:
        ultimas[m] = PlanejamentoAnalise.query.filter_by(user_id=current_user.id, modulo=m)\
            .order_by(PlanejamentoAnalise.id.desc()).first()
    historico = PlanejamentoAnalise.query.filter_by(user_id=current_user.id)\
        .order_by(PlanejamentoAnalise.id.desc()).limit(20).all()
    n_dividas = Divida.query.filter_by(user_id=current_user.id, ativa=True).count()
    return render_template("planejamento/index.html", perfil=p, rg=rg, modulos=pia.MODULOS,
                           ultimas=ultimas, historico=historico, n_dividas=n_dividas)


@planejamento_bp.route("/perfil", methods=["POST"])
@login_required
def salvar_perfil():
    p = _perfil()
    f = request.form
    p.capital_disponivel = _dec(f.get("capital_disponivel"), Decimal("0"))
    p.horas_semana = _int(f.get("horas_semana"), 0)
    p.pessoas_domicilio = _int(f.get("pessoas_domicilio"), 1) or 1
    p.pagamento_extra = _dec(f.get("pagamento_extra"), Decimal("0"))
    p.renda_override = _dec(f.get("renda_override"))
    p.fixas_override = _dec(f.get("fixas_override"))
    p.gatilho_gasto = (f.get("gatilho_gasto") or "").strip()[:1000]
    p.contexto = (f.get("contexto") or "").strip()[:2000]
    db.session.commit()
    flash("Dados de planejamento salvos.", "success")
    return redirect(request.form.get("next") or url_for("planejamento.index"))


@planejamento_bp.route("/rodar/<modulo>", methods=["POST"])
@login_required
def rodar(modulo):
    if modulo not in pia.MODULOS:
        abort(404)
    if modulo == "dividas" and not Divida.query.filter_by(user_id=current_user.id, ativa=True).count():
        flash("Cadastre pelo menos uma dívida antes de rodar o motor.", "warning")
        return redirect(url_for("planejamento.dividas"))
    em_curso = PlanejamentoAnalise.query.filter_by(
        user_id=current_user.id, modulo=modulo, status="processando").first()
    if em_curso and em_curso.created_at > datetime.utcnow() - timedelta(minutes=10):
        return redirect(url_for("planejamento.ver", analise_id=em_curso.id))
    periodo = None
    if modulo == "vazamentos" and request.form.get("de"):
        periodo = pia.ler_periodo(current_user.id, request.form)
    try:
        aid = pia.iniciar_analise(current_app._get_current_object(), current_user.id, modulo,
                                  periodo=periodo)
    except Exception as e:
        db.session.rollback()
        flash(f"Não foi possível preparar a análise: {e}", "danger")
        return redirect(url_for("planejamento.index"))
    return redirect(url_for("planejamento.ver", analise_id=aid))


def _analise_do_usuario(analise_id):
    a = db.session.get(PlanejamentoAnalise, analise_id)
    if not a or a.user_id != current_user.id:
        abort(404)
    return a


@planejamento_bp.route("/analise/<int:analise_id>")
@login_required
def ver(analise_id):
    _expirar_travadas()
    a = _analise_do_usuario(analise_id)
    html = pia.render_markdown(a.resultado) if a.status == "ok" else ""
    return render_template("planejamento/analise.html", a=a, mod=pia.MODULOS[a.modulo],
                           html_resultado=html)


@planejamento_bp.route("/analise/<int:analise_id>/status")
@login_required
def status(analise_id):
    a = _analise_do_usuario(analise_id)
    return jsonify({"status": a.status})


@planejamento_bp.route("/analise/<int:analise_id>/excluir", methods=["POST"])
@login_required
def excluir_analise(analise_id):
    a = _analise_do_usuario(analise_id)
    db.session.delete(a)
    db.session.commit()
    flash("Análise excluída.", "success")
    return redirect(url_for("planejamento.index"))


# ── Dívidas ─────────────────────────────────────────────────────────
@planejamento_bp.route("/dividas", methods=["GET", "POST"])
@login_required
def dividas():
    # Menu Dívidas removido (dez/2026): os dados ficam guardados, mas a tela não abre mais
    if request.method == "GET":
        return redirect(url_for("planejamento.index"))
    p = _perfil()
    if request.method == "POST":
        nome = (request.form.get("nome") or "").strip()
        saldo = _dec(request.form.get("saldo"))
        auto = request.form.get("saldo_auto") == "1"
        taxa = _dec(request.form.get("taxa_mensal"), Decimal("0"))
        minimo = _dec(request.form.get("pagamento_minimo"), Decimal("0"))
        if not nome or ((saldo is None or saldo <= 0) and not auto):
            flash("Informe nome e saldo devedor.", "warning")
        else:
            did = _int(request.form.get("divida_id"), 0)
            d = db.session.get(Divida, did) if did else None
            if d and d.user_id != current_user.id:
                abort(404)
            if not d:
                d = Divida(user_id=current_user.id)
                db.session.add(d)
            d.nome, d.taxa_mensal = nome[:120], taxa
            if d.expense_id:
                # parcela vem sempre do gasto; saldo é recalculado, a menos que você fixe um valor
                d.saldo_manual = not auto
                if not auto:
                    d.saldo = saldo
            else:
                d.saldo, d.pagamento_minimo = saldo, minimo
            db.session.commit()
            pia.sincronizar_dividas_de_gastos(current_user.id)
            flash("Dívida salva.", "success")
        return redirect(url_for("planejamento.dividas"))

    pia.sincronizar_dividas_de_gastos(current_user.id)
    lista = Divida.query.filter_by(user_id=current_user.id, ativa=True).order_by(Divida.id).all()
    candidatos = pia.candidatos_emprestimo(current_user.id)
    restantes = {d.id: pia.parcelas_restantes(d.expense) for d in lista if d.expense}
    cen = None
    if lista:
        try:
            cen = pia.cenarios_antecipacao(current_user.id, extra=float(_dec(request.args.get("extra"), p.pagamento_extra or 0) or 0))
        except Exception as e:
            current_app.logger.exception("cenarios: %s", e)
    rg = pia.resumo_renda_gastos(current_user.id)
    try:
        estouros = pia.estouro_planejados(current_user.id)
    except Exception:
        estouros = []
    extra_param = request.args.get("extra")
    extra = float(_dec(extra_param, p.pagamento_extra or 0) or 0)
    sims, base = pia.comparar_estrategias(current_user.id, extra=extra)
    nomes = {d["id"]: d["nome"] for d in base}
    editar = None
    if request.args.get("editar"):
        editar = db.session.get(Divida, _int(request.args.get("editar")))
        if editar and editar.user_id != current_user.id:
            editar = None
    ultima = PlanejamentoAnalise.query.filter_by(user_id=current_user.id, modulo="dividas")\
        .order_by(PlanejamentoAnalise.id.desc()).first()
    return render_template("planejamento/dividas.html", dividas=lista, sims=sims, nomes=nomes,
                           extra=extra, perfil=p, editar=editar, ultima=ultima,
                           candidatos=candidatos, restantes=restantes, cen=cen, rg=rg,
                           estouros=estouros,
                           mes_br=pia._mes_br)


@planejamento_bp.route("/dividas/<int:divida_id>/excluir", methods=["POST"])
@login_required
def excluir_divida(divida_id):
    d = db.session.get(Divida, divida_id)
    if not d or d.user_id != current_user.id:
        abort(404)
    db.session.delete(d)
    db.session.commit()
    flash("Dívida removida.", "success")
    return redirect(url_for("planejamento.dividas"))


@planejamento_bp.route("/vazamentos/previa")
@login_required
def previa_vazamentos():
    """Mostra o que o app achou nos cartões antes de mandar para a IA."""
    from datetime import date as _date
    from app.utils import get_open_billing_month
    periodo = (pia.ler_periodo(current_user.id, request.args) if request.args.get("de")
               else pia.periodo_estouros_padrao(current_user.id))
    diag = pia.diagnostico_vazamentos(current_user.id, completo=True, periodo=periodo)
    ultima = PlanejamentoAnalise.query.filter_by(user_id=current_user.id, modulo="vazamentos")\
        .order_by(PlanejamentoAnalise.id.desc()).first()
    hoje = _date.today()
    atual = get_open_billing_month(current_user.id, hoje.strftime("%Y-%m"))
    ant = pia._add_mes
    atalhos = [
        ("Fatura aberta", {"modo": "fatura", "de": atual, "ate": atual}),
        ("Última fechada", {"modo": "fatura", "de": ant(atual, -1), "ate": ant(atual, -1)}),
        ("Últimas 3 + aberta", {"modo": "fatura", "de": ant(atual, -3), "ate": atual}),
        ("Últimas 6", {"modo": "fatura", "de": ant(atual, -6), "ate": ant(atual, -1)}),
        ("Últimas 12", {"modo": "fatura", "de": ant(atual, -12), "ate": ant(atual, -1)}),
        ("Este ano (compras)", {"modo": "data", "de": f"{hoje.year}-01-01", "ate": hoje.isoformat()}),
        ("Últimos 30 dias", {"modo": "data", "de": (hoje - timedelta(days=29)).isoformat(),
                             "ate": hoje.isoformat()}),
    ]
    return render_template("planejamento/vazamentos.html", d=diag, ultima=ultima,
                           periodo=periodo, atalhos=atalhos, hoje_iso=hoje.isoformat())


@planejamento_bp.route("/dividas/importar-gastos", methods=["POST"])
@login_required
def importar_gastos():
    """Cria dívidas a partir de gastos recorrentes (empréstimos/financiamentos) do menu Gastos."""
    from app.models import Expense
    ids = [_int(x) for x in request.form.getlist("expense_id")]
    n = 0
    for eid in ids:
        e = db.session.get(Expense, eid)
        if not e or e.payer_id != current_user.id:
            continue
        if Divida.query.filter_by(user_id=current_user.id, expense_id=e.id).first():
            continue
        taxa = _dec(request.form.get(f"taxa_{eid}"), Decimal("0"))
        saldo_inf = _dec(request.form.get(f"saldo_{eid}"))
        d = Divida(user_id=current_user.id, nome=e.description[:120], expense_id=e.id,
                   taxa_mensal=taxa, saldo=saldo_inf or 0, pagamento_minimo=0,
                   saldo_manual=bool(saldo_inf) or e.recurrence_months is None)
        db.session.add(d)
        n += 1
    db.session.commit()
    pia.sincronizar_dividas_de_gastos(current_user.id)
    flash(f"{n} empréstimo(s) importado(s) de Gastos." if n else "Nenhum gasto selecionado.",
          "success" if n else "warning")
    return redirect(url_for("planejamento.dividas"))


# ── Consignados / empréstimos: painel + simulação de liquidação ─────
@planejamento_bp.route("/consignados")
@login_required
def consignados():
    import json
    from app import consignados as cg
    dados = cg.parcelas_detalhe(current_user.id)
    return render_template("planejamento/consignados.html", d=dados,
                           dados_json=json.dumps(dados, ensure_ascii=False).replace("</", "<\\/"))


@planejamento_bp.route("/consignados/taxa", methods=["POST"])
@login_required
def consignados_taxa():
    """Guarda a taxa (% a.m.) do empréstimo na Dívida ligada ao gasto (cria se não existir)."""
    from app.models import Expense
    e = db.session.get(Expense, _int(request.form.get("expense_id")))
    if not e or e.payer_id != current_user.id:
        abort(404)
    taxa = _dec(request.form.get("taxa"))
    if taxa is None or taxa < 0 or taxa > 30:
        flash("Informe a taxa em % ao mês (ex.: 1,85).", "warning")
        return redirect(url_for("planejamento.consignados"))
    d = Divida.query.filter_by(user_id=current_user.id, expense_id=e.id).first()
    if not d:
        d = Divida(user_id=current_user.id, nome=e.description[:120], expense_id=e.id,
                   saldo=0, pagamento_minimo=0, saldo_manual=e.recurrence_months is None)
        db.session.add(d)
    d.taxa_mensal = taxa
    db.session.commit()
    pia.sincronizar_dividas_de_gastos(current_user.id)
    flash(f"Taxa de {e.description} salva: {str(taxa).replace('.', ',')}% a.m.", "success")
    return redirect(url_for("planejamento.consignados") + f"#emp-{e.id}")


@planejamento_bp.route("/consignados/importar-ddc", methods=["POST"])
@login_required
def consignados_importar_ddc():
    """Importa DDCs do BB (PDF): ajusta parcela, prazo e taxa do empréstimo e guarda a posição do banco."""
    import json
    from datetime import date as _date
    from app import consignados as cg, ddc_bb
    from app.models import Expense, DdcContrato
    volta = ("planejamento.consignados" if request.form.get("voltar") == "consignados"
             else "planejamento.plano_liquidacao")
    arqs = [a for a in request.files.getlist("ddc") if a and a.filename]
    if not arqs:
        flash("Escolha um ou mais PDFs do DDC.", "warning")
        return redirect(url_for(volta))
    lst = cg.emprestimos(current_user.id)
    msgs, erros = [], []
    for a in arqs[:10]:
        try:
            ddc = ddc_bb.ler_ddc(a.read())
        except Exception as ex:
            erros.append(f"{a.filename}: {ex}")
            continue
        cand = sorted((abs(x["parcela"] - ddc["parcela"]), x) for x in lst if not x["sem_prazo"])
        cand = [c for c in cand if c[0] <= max(1.0, ddc["parcela"] * 0.005)]
        if not cand:
            erros.append(f"{a.filename}: nenhum empréstimo em Gastos com parcela de R$ {ddc['parcela']:.2f}")
            continue
        e = db.session.get(Expense, cand[0][1]["id"])
        DdcContrato.query.filter_by(user_id=current_user.id, expense_id=e.id).delete()
        db.session.add(DdcContrato(user_id=current_user.id, expense_id=e.id, contrato=str(ddc["contrato"])[:30],
                                   posicao=_date.fromisoformat(ddc["posicao"]),
                                   dados=json.dumps(ddc, ensure_ascii=False)))
        # parcela e prazo do gasto passam a seguir o banco
        ult = _date.fromisoformat(ddc["ultimo_venc"])
        if e.share_mode not in ("split", "integral"):
            e.amount = ddc["parcela"]
        n = (ult.year - e.spent_at.year) * 12 + (ult.month - e.spent_at.month) + 1
        if n > 0:
            e.recurrence_months = n
        d = Divida.query.filter_by(user_id=current_user.id, expense_id=e.id).first()
        if not d:
            d = Divida(user_id=current_user.id, nome=e.description[:120], expense_id=e.id,
                       saldo=0, pagamento_minimo=0, saldo_manual=False)
            db.session.add(d)
        d.taxa_mensal = ddc["taxa"]
        conf = ddc_bb.conferir(ddc)
        _brl = lambda v: f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        msgs.append(f"{e.description}: {_brl(ddc['saldo_liq'])} para liquidar em "
                    f"{_date.fromisoformat(ddc['posicao']).strftime('%d/%m/%Y')}, {ddc['em_ser']} parcelas a "
                    f"{('%.2f' % ddc['taxa']).replace('.', ',')}% a.m.; a regra do app chega a "
                    f"{_brl(conf['saldo_app'])} (diferença de {_brl(abs(conf['dif_saldo']))})")
    db.session.commit()
    try:
        pia.sincronizar_dividas_de_gastos(current_user.id)
    except Exception:
        pass
    _plano_atualiza_params(current_user.id)
    for m in msgs:
        flash("DDC importado — " + m, "success")
    for m in erros:
        flash("Não importei " + m, "warning")
    return redirect(url_for(volta))


# ── Plano de liquidação: acompanhamento da execução mês a mês ───────
_PLANO_IDS = ("bb2", "bb", "bb3", "fun")


PLANO_INICIO = (2026, 12)   # 1º mês do cronograma do Plano de liquidação


def _params_ddc(pid, ddc):
    """Parâmetros do plano a partir do DDC: saldo pela Tabela Price um mês antes da 1ª parcela do plano."""
    from datetime import date as _date
    P, i = float(ddc["parcela"]), float(ddc["taxa"]) / 100
    ult = _date.fromisoformat(ddc["ultimo_venc"])
    pri = _date.fromisoformat(ddc["primeiro_venc"])
    y0, m0 = max(PLANO_INICIO, (pri.year, pri.month))
    n = (ult.year - y0) * 12 + (ult.month - m0) + 1
    bal = P * (1 - (1 + i) ** -n) / i if i > 0 else P * n
    return {"id": pid, "bal": round(bal, 2), "parc": round(P, 2), "rate": float(ddc["taxa"])}


def _plano_atualiza_params(user_id):
    """Depois de importar DDCs, atualiza saldos/parcelas/taxas de partida do plano salvo."""
    import json
    from app.models import PlanoLiquidacao
    p = PlanoLiquidacao.query.filter_by(user_id=user_id).first()
    if not p:
        return
    try:
        est = json.loads(p.estado or "{}")
    except Exception:
        return
    sug = _sugestao_plano(user_id)
    params = {x["id"]: x for x in (est.get("params") or []) if isinstance(x, dict)}
    for pid, v in sug.items():
        if v.get("ddc"):
            params[pid] = {k: v[k] for k in ("id", "bal", "parc", "rate")}
    est["params"] = list(params.values()) or None
    p.estado = json.dumps(est, ensure_ascii=False)
    db.session.commit()


def _sugestao_plano(user_id):
    """Saldo para quitar hoje, parcela e taxa dos consignados do plano, lidos do menu Consignados
    (ou do DDC importado, quando houver)."""
    from app import consignados as cg
    out = {}
    ddcs = cg.ddcs_do_usuario(user_id)
    try:
        lst = cg.emprestimos(user_id)
    except Exception:
        return out
    for x in lst:
        pid = cg.plano_id_do_nome(x.get("nome"))
        if not pid:
            continue
        if pid in out or not x.get("saldo_hoje"):
            continue
        if x["id"] in ddcs:
            out[pid] = dict(_params_ddc(pid, ddcs[x["id"]]), ddc=True)
            continue
        out[pid] = {"id": pid, "bal": round(float(x["saldo_hoje"]), 2),
                    "parc": round(float(x["parcela"] or 0), 2), "rate": float(x["taxa"] or 0)}
    return out


@planejamento_bp.route("/plano-liquidacao")
@login_required
def plano_liquidacao():
    import json
    from app.models import PlanoLiquidacao
    p = PlanoLiquidacao.query.filter_by(user_id=current_user.id).first()
    try:
        estado = json.loads(p.estado) if p and p.estado else {}
    except Exception:
        estado = {}
    sug = _sugestao_plano(current_user.id)
    # Quanto custa quitar hoje todos os empréstimos (menu Consignados; regra do banco quando há DDC)
    quitar = {"total": 0.0, "itens": [], "data": None}
    try:
        from app import consignados as cg
        from datetime import date as _date
        for x in cg.emprestimos(current_user.id):
            if x.get("saldo_hoje"):
                quitar["itens"].append({"nome": x["nome"], "valor": round(float(x["saldo_hoje"]), 2),
                                        "banco": bool(x.get("ddc")),
                                        "id": cg.plano_id_do_nome(x.get("nome"))})
                quitar["total"] += float(x["saldo_hoje"])
        quitar["total"] = round(quitar["total"], 2)
        quitar["data"] = _date.today().strftime("%d/%m/%Y")
    except Exception:
        pass
    dados = json.dumps({"estado": estado, "sugestao": sug, "quitar": quitar,
                        "salvar": url_for("planejamento.plano_liquidacao_salvar")},
                       ensure_ascii=False).replace("</", "<\\/")
    return render_template("planejamento/plano_liquidacao.html", dados=dados,
                           atualizado=p.updated_at if p else None)


def _cronograma_plano(cr):
    """{YYYY-MM: {parcelas: {id: valor}, antec: valor}} vindo da tela (validado)."""
    out = {}
    if not isinstance(cr, dict):
        return out
    for k, v in list(cr.items())[:400]:
        if not (isinstance(k, str) and len(k) == 7 and k[4] == "-" and isinstance(v, dict)):
            continue
        parc = {}
        for pid, val in (v.get("parcelas") or {}).items():
            if pid in _PLANO_IDS + ("novo",):
                try:
                    parc[pid] = round(max(0.0, float(val)), 2)
                except (TypeError, ValueError):
                    pass
        try:
            antec = round(max(0.0, float(v.get("antec") or 0)), 2)
        except (TypeError, ValueError):
            antec = 0.0
        out[k] = {"parcelas": parc, "antec": antec}
    return out


def _mensal_plano(v):
    try:
        v = float(v)
        return v if 0 <= v <= 1_000_000 else 3000.0
    except (TypeError, ValueError):
        return 3000.0


@planejamento_bp.route("/plano-liquidacao/salvar", methods=["POST"])
@login_required
def plano_liquidacao_salvar():
    import json
    from app.models import PlanoLiquidacao
    o = request.get_json(silent=True)
    if not isinstance(o, dict) or not isinstance(o.get("realized", {}), dict):
        return jsonify(ok=False, erro="dados inválidos"), 400
    realized = {}
    for k, v in (o.get("realized") or {}).items():
        if isinstance(k, str) and len(k) == 7 and k[4] == "-" and isinstance(v, dict):
            try:
                realized[k] = {"antec": max(0.0, round(float(v.get("antec") or 0), 2))}
                if v.get("modo") in ("ultimas", "metade"):
                    realized[k]["modo"] = v["modo"]
            except (TypeError, ValueError):
                continue
    uso97 = {}
    for k, v in (o.get("uso97") or {}).items() if isinstance(o.get("uso97"), dict) else []:
        if isinstance(k, str) and len(k) == 7 and k[4] == "-":
            try:
                uso97[k] = max(0.0, min(500000.0, round(float(v or 0), 2)))
            except (TypeError, ValueError):
                continue
    params = []
    for it in o.get("params") or []:
        if isinstance(it, dict) and it.get("id") in _PLANO_IDS:
            try:
                params.append({"id": it["id"], "bal": float(it["bal"]),
                               "parc": float(it["parc"]), "rate": float(it["rate"])})
            except (TypeError, ValueError, KeyError):
                continue
    estado = {"v": 1,
              "catchup": o.get("catchup") if o.get("catchup") in ("aporte", "6m", "none") else "aporte",
              "op97": bool(o.get("op97", True)), "uso97": uso97, "realized": realized,
              "mensal": _mensal_plano(o.get("mensal")),
              "desde": o.get("desde") if isinstance(o.get("desde"), str) and len(o.get("desde")) == 7 and o.get("desde")[4] == "-" else "2027-01",
              "params": params or None,
              "espelhar": bool(o.get("espelhar", True)),
              "cronograma": _cronograma_plano(o.get("cronograma"))}
    p = PlanoLiquidacao.query.filter_by(user_id=current_user.id).first()
    if not p:
        p = PlanoLiquidacao(user_id=current_user.id)
        db.session.add(p)
    p.estado = json.dumps(estado, ensure_ascii=False)
    db.session.commit()
    return jsonify(ok=True)
