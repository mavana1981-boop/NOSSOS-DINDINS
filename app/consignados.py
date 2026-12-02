"""
Painel de Consignados / Empréstimos (menu Planejamento → Consignados).

Junta os empréstimos lançados no menu Gastos (recorrentes com prazo ou com cara
de empréstimo), usa a taxa de juros guardada na Dívida ligada ao gasto e monta o
cronograma das parcelas que faltam. A simulação de liquidação/antecipação mês a mês
roda no navegador (templates/planejamento/consignados.html) com estes dados.
"""
import json
from datetime import date

from app.planejamento_ia import (KW_EMPRESTIMO, _norm, _tem, _parcela_do_usuario,
                                 saldo_estimado, aportes_eventuais, _f)

KW_CONSIGNADO = ["consign"]


def _ym(y, m):
    return f"{y:04d}-{m:02d}"


def _add(y, m, n):
    t = y * 12 + (m - 1) + n
    return t // 12, t % 12 + 1


def _ids_salario_mes(user_id):
    """Gastos já usados como consignado no 'Calcular Salário do Mês'."""
    from app.models import SalarioMes
    ids = set()
    try:
        for s in SalarioMes.query.filter_by(user_id=user_id).all():
            for it in s.itens():
                if it.get("expense_id"):
                    ids.add(int(it["expense_id"]))
    except Exception:
        pass
    return ids


def _cronograma(e, y0, m0):
    """Parcelas que vencem do mês que vem até o fim do empréstimo."""
    fy, fm = _add(e.spent_at.year, e.spent_at.month, e.recurrence_months - 1)
    futuras, k = [], 1
    while True:
        y, m = _add(y0, m0, k)
        if (y, m) > (fy, fm):
            break
        if e.is_active_on(y, m):
            num = (y - e.spent_at.year) * 12 + (m - e.spent_at.month) + 1
            futuras.append({"mes": _ym(y, m), "num": num, "d": k})
        k += 1
    return futuras, _ym(fy, fm)


def ddcs_do_usuario(user_id):
    """{expense_id: dados do último DDC importado}."""
    from app.models import DdcContrato
    out = {}
    try:
        for r in DdcContrato.query.filter_by(user_id=user_id).order_by(DdcContrato.posicao.asc(),
                                                                         DdcContrato.id.asc()).all():
            try:
                out[r.expense_id] = json.loads(r.dados)
            except Exception:
                pass
    except Exception:
        pass
    return out


def emprestimos(user_id, hoje=None):
    """Lista de empréstimos do usuário (consignados primeiro)."""
    from app.models import Expense, Divida
    from app import ddc_bb
    hoje = hoje or date.today()
    ddcs = ddcs_do_usuario(user_id)
    y0, m0 = hoje.year, hoje.month
    salario_ids = _ids_salario_mes(user_id)
    dividas = {d.expense_id: d for d in Divida.query.filter(
        Divida.user_id == user_id, Divida.expense_id != None).all()}  # noqa: E711

    out = []
    for e in Expense.query.filter_by(payer_id=user_id, kind="recorrente").all():
        nome_n = _norm(f"{e.description} {e.category or ''}")
        consig = _tem(nome_n, KW_CONSIGNADO) or e.id in salario_ids
        if not (consig or _tem(nome_n, KW_EMPRESTIMO) or e.id in dividas):
            continue                       # recorrente comum (luz, escola…)
        parcela = _parcela_do_usuario(e, user_id)
        d = dividas.get(e.id)
        item = {
            "id": e.id, "nome": e.description, "categoria": e.category or "",
            "consignado": bool(consig), "parcela": parcela,
            "taxa": _f(d.taxa_mensal) if d else 0.0,
            "sem_prazo": e.recurrence_months is None, "total": e.recurrence_months,
            "inicio": _ym(e.spent_at.year, e.spent_at.month),
            "pagas": None, "atual": None, "futuras": [], "fim": None,
            "saldo_hoje": None, "nominal_restante": None,
        }
        if e.recurrence_months:
            diff = (y0 - e.spent_at.year) * 12 + (m0 - e.spent_at.month)
            if diff >= e.recurrence_months:
                continue                   # já terminou
            futuras, fim = _cronograma(e, y0, m0)
            item.update({
                "pagas": max(diff, 0),                     # até o mês passado
                "atual": diff + 1 if diff >= 0 else None,  # parcela deste mês
                "futuras": futuras, "fim": fim,
                "saldo_hoje": saldo_estimado(parcela, item["taxa"], len(futuras)),
                "nominal_restante": round(parcela * len(futuras), 2),
            })
            ddc = ddcs.get(e.id)
            if ddc and item["taxa"]:
                # Regra do banco (DDC): desconto pela taxa do contrato por meses + dias/30 até cada vencimento.
                import calendar as _cal
                dia = int(ddc.get("dia_venc") or 21)
                def _venc(ym):
                    yy, mm = int(ym[:4]), int(ym[5:7])
                    return date(yy, mm, min(dia, _cal.monthrange(yy, mm)[1]))
                soma = 0.0
                for f in futuras:
                    f["e"] = round(ddc_bb.expoente_banco(hoje, _venc(f["mes"])), 4)
                    soma += ddc_bb.vp_banco(parcela, item["taxa"], hoje, _venc(f["mes"]))
                venc_mes = date(y0, m0, min(dia, _cal.monthrange(y0, m0)[1]))
                pend = item["atual"] and venc_mes > hoje        # a deste mês ainda não venceu
                if pend:
                    soma += ddc_bb.vp_banco(parcela, item["taxa"], hoje, venc_mes)
                item["saldo_hoje"] = round(soma, 2)
                item["nominal_restante"] = round(parcela * (len(futuras) + (1 if pend else 0)), 2)
                conf = ddc_bb.conferir(ddc)
                item["ddc"] = {"posicao": ddc["posicao"], "saldo_banco": ddc["saldo_liq"],
                               "contrato_fim": str(ddc.get("contrato", ""))[-4:], "taxa": ddc["taxa"],
                               "cet": ddc.get("cet"), "dia": dia, "pendente_mes": bool(pend),
                               "dif": conf["dif_saldo"], "ultimo": ddc["ultimo_venc"][:7],
                               "em_ser": ddc["em_ser"]}
        out.append(item)
    out.sort(key=lambda x: (not x["consignado"], x["sem_prazo"], -(x["nominal_restante"] or 0)))
    return out


def dados_painel(user_id, hoje=None):
    hoje = hoje or date.today()
    lst = emprestimos(user_id, hoje)
    com_prazo = [x for x in lst if not x["sem_prazo"]]
    try:
        eventuais = {k: round(v, 2) for k, v in sorted(aportes_eventuais(user_id, 100).items())}
    except Exception:
        eventuais = {}
    no_mes = [x for x in lst if x["atual"] or x["sem_prazo"]]
    kpi = {
        "mensal": round(sum(x["parcela"] for x in no_mes), 2),
        "mensal_consig": round(sum(x["parcela"] for x in no_mes if x["consignado"]), 2),
        "nominal": round(sum(x["nominal_restante"] for x in com_prazo), 2),
        "saldo": round(sum(x["saldo_hoje"] for x in com_prazo), 2),
        "fim": max((x["fim"] for x in com_prazo), default=None),
        "sem_taxa": sum(1 for x in com_prazo if not x["taxa"]),
        "n": len(lst), "n_consig": sum(1 for x in lst if x["consignado"]),
    }
    kpi["juros_a_vencer"] = round(kpi["nominal"] - kpi["saldo"], 2)
    hoje_ym = _ym(hoje.year, hoje.month)
    return {"lista": lst, "kpi": kpi, "hoje": hoje_ym, "eventuais": eventuais,
            "json": json.dumps({"emprestimos": [x for x in com_prazo if x["futuras"]],
                                "hoje": hoje_ym, "eventuais": eventuais},
                               ensure_ascii=False).replace("</", "<\\/")}


# ── Plano de liquidação ↔ empréstimos lançados em Gastos ──
def plano_id_do_nome(nome):
    """bb2 / bb / bb3 / fun a partir da descrição do gasto (mesma regra do Plano de liquidação)."""
    n = (nome or "").lower()
    if "funpresp" in n:
        return "fun"
    if "bb 3" in n or "bb3" in n:
        return "bb3"
    if "bb 2" in n or "bb2" in n:
        return "bb2"
    if "bb" in n.split() or n.strip().endswith(" bb"):
        return "bb"
    return None


def plano_espelho(user_id):
    """
    Cronograma salvo do Plano de liquidação para espelhar no Fluxo de Caixa.
    Retorna None se não houver plano ou se o espelho estiver desligado; senão
    {"meses": {"YYYY-MM": {"parcelas": {id: valor}, "antec": valor}}, "ini": "YYYY-MM", "fim": "YYYY-MM"}.
    """
    import json as _json
    from app.models import PlanoLiquidacao
    try:
        p = PlanoLiquidacao.query.filter_by(user_id=user_id).first()
        est = _json.loads(p.estado) if p and p.estado else {}
    except Exception:
        return None
    if not est.get("espelhar", True):
        return None
    cr = est.get("cronograma") or {}
    if not isinstance(cr, dict) or not cr:
        return None
    ks = sorted(cr)
    return {"meses": cr, "ini": ks[0], "fim": ks[-1], "op97": bool(est.get("op97", True))}


# ── Menu Consignados: parcelas de cada empréstimo (DDC) e liquidação por seleção ──
def parcelas_detalhe(user_id, hoje=None):
    """
    Para cada empréstimo, as parcelas em aberto com:
      valor (da parcela), principal (amortização pela tabela Price na taxa do contrato),
      juros (valor − principal) e liquidar (valor para liquidação hoje).
    Com DDC importado: parcelas, vencimentos e valores do DDC, e o valor de hoje pela regra
    do BB (taxa do contrato, meses inteiros + dias/30). Sem DDC: cronograma de Gastos, a
    partir do mês que vem, descontado por meses inteiros.
    """
    from app import ddc_bb
    hoje = hoje or date.today()
    ddcs = ddcs_do_usuario(user_id)
    out = []
    for x in emprestimos(user_id, hoje):
        ddc = ddcs.get(x["id"])
        taxa = float(x["taxa"] or 0)
        i = taxa / 100.0
        parc = []
        if ddc and ddc.get("parcelas"):
            taxa = float(ddc.get("taxa") or taxa)
            i = taxa / 100.0
            for p in ddc["parcelas"]:
                v = date.fromisoformat(p["venc"])
                if v < hoje:
                    continue                      # já venceu (paga em folha depois da posição do DDC)
                parc.append({"n": p["n"], "venc": v.isoformat(), "valor": float(p["valor"]),
                             "liquidar": ddc_bb.vp_banco(p["valor"], taxa, hoje, v),
                             "ddc_atualizado": p.get("atualizado")})
            fonte = "ddc"
        elif x["futuras"]:
            for f in x["futuras"]:
                parc.append({"n": f["num"], "venc": f["mes"] + "-01", "mes_apenas": True,
                             "valor": float(x["parcela"]),
                             "liquidar": float(x["parcela"]) / (1 + i) ** f["d"] if i > 0 else float(x["parcela"])})
            fonte = "gastos"
        else:
            fonte = None
        parc.sort(key=lambda p: p["venc"])
        m = len(parc)
        for k, p in enumerate(parc, start=1):
            princ = p["valor"] / (1 + i) ** (m - k + 1) if i > 0 else p["valor"]
            p["principal"] = round(princ, 2)
            p["juros"] = round(p["valor"] - princ, 2)
            p["liquidar"] = round(p["liquidar"], 2)
            p["valor"] = round(p["valor"], 2)
        out.append({
            "id": x["id"], "nome": x["nome"], "categoria": x["categoria"], "consignado": x["consignado"],
            "parcela": x["parcela"], "taxa": taxa, "sem_prazo": x["sem_prazo"], "total": x["total"],
            "fonte": fonte, "parcelas": parc,
            "ddc": ({"posicao": ddc["posicao"], "saldo_liq": ddc["saldo_liq"], "contrato": str(ddc.get("contrato", "")),
                     "produto": ddc.get("produto"), "cet": ddc.get("cet"), "qtd": ddc.get("qtd")} if ddc else None),
            "soma_valor": round(sum(p["valor"] for p in parc), 2),
            "soma_principal": round(sum(p["principal"] for p in parc), 2),
            "soma_juros": round(sum(p["juros"] for p in parc), 2),
            "soma_liquidar": round(sum(p["liquidar"] for p in parc), 2),
        })
    return {"hoje": hoje.isoformat(), "emprestimos": out}
