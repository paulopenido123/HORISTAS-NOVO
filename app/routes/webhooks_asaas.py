"""
Webhook do Asaas: recebe a notificação de pagamento confirmado e credita
o saldo do médico automaticamente.

Configuração no painel do Asaas: Settings > Integrações > Webhooks,
apontando para https://sua-url.com/webhooks/asaas, evento
"PAYMENT_RECEIVED" (e "PAYMENT_CONFIRMED" para cobrir PIX confirmado
antes da compensação).
"""
from flask import Blueprint, request, jsonify
from app.config import Config
from app.services import creditos_service as creditos_db
from app.services import supabase_client as db
from app.services import notificacao_saldo

webhooks_asaas_bp = Blueprint("webhooks_asaas", __name__)


def confirmar_pagamento_e_creditar(asaas_payment_id: str) -> bool:
    """
    Função central chamada tanto pelo webhook quanto pelo fallback de
    consulta manual (medico_painel.status_pagamento). Idempotente: se o
    pagamento já estiver marcado como pago, não credita de novo.

    Se for o PRIMEIRO pagamento confirmado do médico, libera o
    assistente de WhatsApp automaticamente (sem precisar do admin
    clicar em nada) e avisa o médico + os administradores.
    """
    pagamento = creditos_db.obter_pagamento_por_asaas_id(asaas_payment_id)
    if pagamento is None:
        print(f"[webhook_asaas] Pagamento {asaas_payment_id} não encontrado no nosso banco.")
        return False

    if pagamento["status"] == "pago":
        return True  # já processado antes, evita creditar duas vezes

    medico_id = pagamento["medico_id"]
    era_primeiro_pagamento = not creditos_db.medico_tem_pagamento_confirmado(medico_id)

    # v128: "reivindica" o pagamento de forma atômica -- se dois avisos chegarem juntos, só um credita.
    if not creditos_db.reivindicar_pagamento_pago(pagamento["id"]):
        return True
    try:
        _creditar_compra(pagamento, medico_id)
    except Exception:
        # não deixa o pagamento "pago" sem crédito: volta para pendente para o Asaas avisar de novo
        creditos_db.desfazer_pagamento_pago(pagamento["id"])
        raise
    horas_pacote = pagamento.get("horas_pacote")

    # Item 4 (pedido do Paulo em 11/09/2026): recibo por e-mail da compra
    # de horas -- não pode quebrar o crédito já dado se o e-mail falhar
    # (mesmo padrão de sempre, ver reserva_service._pos_reserva).
    try:
        medico_recibo = db.get_medico_by_id(medico_id)
        if medico_recibo and medico_recibo.get("email"):
            from app.services import email_service
            email_service.notificar_recibo_compra_horas(
                nome=medico_recibo["nome"],
                valor=float(pagamento["valor"]),
                horas=horas_pacote,
                forma_pagamento=pagamento.get("forma_pagamento") or "PIX",
                destinatario=medico_recibo["email"],
                codigo_pagamento=asaas_payment_id,
            )
    except Exception as e:
        print(f"[webhooks_asaas] Erro ao mandar recibo por e-mail: {e}")

    if era_primeiro_pagamento:
        _liberar_assistente_pelo_primeiro_pagamento(medico_id)

    return True


def _creditar_compra(pagamento: dict, medico_id: str) -> None:
    asaas_payment_id = pagamento.get('asaas_payment_id')
    # Credita as horas compradas (ver medico_painel.comprar_creditos) --
    # pagamento antigo, sem valor_salas preenchido, credita o valor todo.
    valor_salas = float(pagamento.get("valor_salas") or pagamento["valor"])
    horas_pacote = pagamento.get("horas_pacote")

    if valor_salas > 0:
        descricao = "Recarga via PIX (Asaas) — reserva de salas"
        if horas_pacote:
            # o saldo é em R$ e vira horas pelo preço da hora avulsa: credita
            # horas x preço avulso (e não só o valor pago, que tem desconto
            # por volume) para o médico receber exatamente as horas compradas.
            valor_salas = creditos_db.valor_credito_pacote(horas_pacote, valor_salas)
            # compra de um pacote fechado (6h/12h/24h/48h) -- grava a
            # quantidade EXATA de horas na transação, em vez de deixar
            # pra estimar depois a partir do valor pago (ver
            # creditos_service.horas_compradas_medico).
            descricao = f"Recarga via {pagamento.get('forma_pagamento', 'PIX')} (Asaas) — pacote de {horas_pacote}h"
        creditos_db.registrar_transacao(
            medico_id=medico_id, tipo="compra", valor=valor_salas,
            descricao=descricao,
            pagamento_id=pagamento["id"], carteira="salas",
            quantidade_horas=horas_pacote,
        )


def _liberar_assistente_pelo_primeiro_pagamento(medico_id: str):
    from app.services import notificacao_boas_vindas
    from app.services import notificacoes_operacionais_service as notif_op

    medico = db.get_medico_by_id(medico_id)
    if medico is None:
        return

    resultado = creditos_db.ativar_assistente(medico_id)
    if resultado["ja_estava_ativo"]:
        return  # já tinha sido ligado manualmente antes — não manda boas-vindas de novo

    notificacao_boas_vindas.enviar_boas_vindas(medico)
    notif_op.avisar_admins(
        f"💰 Primeiro pagamento confirmado! {medico['nome']} ({medico.get('telefone') or 'sem telefone'}) já tem o "
        f"assistente de WhatsApp liberado automaticamente (Módulo 1 — Venda de Horas Avulsas)."
    )


@webhooks_asaas_bp.route("/webhooks/asaas", methods=["POST"])
def receber_webhook():
    # Validação simples: se um token foi configurado, exige ele no header
    if Config.ASAAS_WEBHOOK_TOKEN:
        token_recebido = request.headers.get("asaas-access-token")
        if token_recebido != Config.ASAAS_WEBHOOK_TOKEN:
            return jsonify({"erro": "Token inválido."}), 401

    payload = request.get_json(force=True, silent=True) or {}
    evento = payload.get("event")
    pagamento_asaas = payload.get("payment", {})
    payment_id = pagamento_asaas.get("id")

    # v131: cobranças da assinatura da Dora (não são compra de horas)
    from app.services import dora_assinatura_service as dora_ass
    try:
        if pagamento_asaas.get("subscription") and payment_id:
            if evento in ("PAYMENT_RECEIVED", "PAYMENT_CONFIRMED"):
                dora_ass.registrar_pagamento(pagamento_asaas)
            elif evento in ("PAYMENT_REFUNDED", "PAYMENT_CHARGEBACK_REQUESTED", "PAYMENT_CHARGEBACK_DISPUTE"):
                dora_ass.registrar_pagamento(pagamento_asaas, estornado=True)
            return jsonify({"status": "ok"}), 200
        if evento in ("SUBSCRIPTION_DELETED", "SUBSCRIPTION_INACTIVATED") and (payload.get("subscription") or {}).get("id"):
            dora_ass.assinatura_encerrada(payload["subscription"]["id"])
            return jsonify({"status": "ok"}), 200
    except Exception as e:
        print(f"[webhook_asaas] assinatura Dora: {type(e).__name__}: {e}", flush=True)
        return jsonify({"erro": "falha ao processar"}), 500  # o Asaas tenta de novo

    if evento in ("PAYMENT_RECEIVED", "PAYMENT_CONFIRMED") and payment_id:
        if pagamento_asaas.get("billingType"):
            creditos_db.atualizar_forma_pagamento(payment_id, pagamento_asaas["billingType"])   # v141: link avulso (Pix ou cartão)
        confirmar_pagamento_e_creditar(payment_id)

    return jsonify({"status": "ok"}), 200
