"""
Cartões adicionais que NÃO entram nos gastos do app.

Compras feitas nesses finais (ex.: 2880, cartão adicional) são ignoradas em
todas as portas de entrada — Open Finance (Pluggy), notificação da Carteira do
Google, notificação do Ourocard e importação de fatura em PDF — e lançamentos
que já tenham entrado são marcados como excluídos.

Finais extras podem ser informados na variável de ambiente
CARTOES_IGNORADOS (separados por vírgula).
"""
import os
import re

FINAIS_PADRAO = {"2880"}
MARCA = "🚫 Cartão adicional final {final} — fora dos gastos do mês"


def finais_ignorados():
    extra = {f.strip()[-4:] for f in os.environ.get("CARTOES_IGNORADOS", "").split(",")
             if f.strip()}
    return FINAIS_PADRAO | extra


def _quatro(valor):
    dig = re.sub(r"\D", "", str(valor or ""))
    return dig[-4:] if len(dig) >= 4 else None


def final_ignorado(final):
    """O final (ou número mascarado) é de cartão ignorado?"""
    f = _quatro(final)
    return bool(f) and f in finais_ignorados()


def final_da_tx_pluggy(tx):
    """Final do cartão (físico/adicional) que fez a compra, pelo que a Pluggy informa."""
    meta = tx.get("creditCardMetadata") or {}
    for chave in ("cardNumber", "cardLastDigits", "card_number"):
        f = _quatro(meta.get(chave))
        if f:
            return f
    return None


def tx_pluggy_ignorada(tx):
    return final_ignorado(final_da_tx_pluggy(tx))


def instrucao_ia():
    """Trecho para os prompts de leitura de fatura em PDF/imagem."""
    finais = ", ".join(sorted(finais_ignorados()))
    return (
        "\nREGRA EXTRA: em cada transação inclua \"card_final\" com os 4 últimos dígitos do "
        "cartão da seção em que ela aparece (quando a fatura separar por cartão). "
        f"NÃO extraia compras dos cartões de final {finais} (cartão adicional): omita-as."
    )


def excluir_lancamento(entry, final=None):
    """Marca como excluído (soft) o lançamento e as parcelas automáticas dele.
    Não faz commit. Devolve True se mudou algo."""
    if not entry or entry.status == "excluido":
        return False
    from app.utils import excluir_parcelas_futuras
    entry.status = "excluido"
    excluir_parcelas_futuras(entry, commit=False)
    marca = MARCA.format(final=_quatro(final) or "/".join(sorted(finais_ignorados())))
    if marca not in (entry.notes or ""):
        entry.notes = ((entry.notes + " · ") if entry.notes else "") + marca
        entry.notes = entry.notes[:2000]
    return True


def limpar_lancamentos_carteira(user_id=None):
    """Exclui lançamentos que já entraram pelas notificações (Carteira/Ourocard)
    com final de cartão ignorado. Devolve a quantidade excluída."""
    from app import db
    from app.models import CarteiraNotificacao
    q = CarteiraNotificacao.query.filter(CarteiraNotificacao.final.in_(finais_ignorados()),
                                         CarteiraNotificacao.entry_id.isnot(None))
    if user_id:
        q = q.filter(CarteiraNotificacao.user_id == user_id)
    n = 0
    for reg in q.all():
        if excluir_lancamento(reg.entry, reg.final):
            n += 1
        if reg.resultado == "lancado":
            reg.resultado = "ignorada"
            reg.detalhe = f"cartão adicional final {reg.final} — fora dos gastos do mês"
    if n:
        db.session.commit()
    return n
