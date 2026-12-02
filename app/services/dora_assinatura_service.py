"""
ASSINATURA DA DORA (v131, pedido do Paulo em 30/11/2026): R$ 49/mês via Asaas (cartão recorrente ou Pix mensal).
A Dora só agenda para o médico enquanto houver pagamento em dia (sem cortesia), com a Dora liberada pelo
admin, ativada pelo médico e o cadastro apto (especialidade + forma de atendimento). Sem tolerância: passou o último dia
coberto, ela deixa de agendar e de citar o nome do médico.
"""
from datetime import date, datetime, timedelta
from app.config import Config
from app.services import supabase_client as db
from app.services import asaas_client


class AssinaturaErro(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.msg, self.status = msg, status


def _hoje() -> date:
    return (datetime.utcnow() - timedelta(hours=3)).date()


def _d(v):
    return v if isinstance(v, date) and not isinstance(v, datetime) else date.fromisoformat(str(v)[:10]) if v else None


def acesso_pago(m: dict) -> bool:
    """Pagamento em dia (último dia coberto >= hoje). Não existe mais cortesia (removida na v132)."""
    ate = _d(m.get("dora_pago_ate"))
    return bool(ate and ate >= _hoje())


def faltando_para_dora(m: dict) -> list[str]:
    """O que falta no cadastro para a Dora poder agendar (especialidade e forma de atendimento são obrigatórias)."""
    f = []
    if not (m.get("especialidade") or "").strip():
        f.append("especialidade")
    try:
        valor_ok = float(m.get("valor_consulta") or 0) > 0
    except (TypeError, ValueError):
        valor_ok = False
    if not valor_ok:
        f.append("valor da consulta particular")
    if not (m.get("convenios") or (m.get("formas_pagamento") or "").strip()):
        f.append("forma de atendimento (convênios aceitos e/ou formas de pagamento)")
    return f


CAMPOS_DORA = {"especialidade": ["especialidade"], "forma de atendimento (convênios aceitos e/ou formas de pagamento)": ["convenios", "formas_pagamento"],
               "valor da consulta particular": ["valor_consulta"]}


def dora_contratada(m: dict) -> bool:
    """Já contratou (assinatura criada/paga) ou está ON: a partir daí o médico é avisado do que falta no cadastro."""
    return bool(m and (m.get("dora_liberada") or m.get("dora_assinatura_id") or m.get("dora_pago_ate")))


def pendencias_dora(m: dict) -> list[dict]:
    """[{rotulo, campos:[ids dos campos em Meus dados]}] do que falta, só para quem contratou a Dora."""
    if not dora_contratada(m):
        return []
    falt = faltando_para_dora(m)
    return [{"rotulo": r, "campos": ids} for r, ids in CAMPOS_DORA.items() if r in falt]


def dora_pode_agendar(m: dict) -> bool:
    """v132: o "Dora ON" é o interruptor. Pagamento liga sozinho, vencimento desliga sozinho (expirar_vencidas) e o admin
    liga/desliga à mão a qualquer momento, com ou sem pagamento. v134: o ÚNICO pré-requisito é o pagamento (ON); cadastro
    incompleto (especialidade, forma de atendimento, valor) NÃO bloqueia: o médico é avisado e os campos ficam em vermelho."""
    return bool(m and m.get("dora_liberada") and m.get("dora_ativa") and m.get("autorizado") is not False)


def _adicionar_mes(d: date) -> date:
    ano, mes = (d.year + (d.month == 12), 1 if d.month == 12 else d.month + 1)
    ultimo = [31, 29 if ano % 4 == 0 and (ano % 100 or ano % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][mes - 1]
    return date(ano, mes, min(d.day, ultimo))


def recalcular_pago_ate(medico_id: str) -> date | None:
    """Último dia coberto = maior (vencimento + 1 mês - 1 dia) entre os pagamentos com status 'pago'."""
    linhas = db.get_client().table("dora_pagamentos").select("vencimento").eq("medico_id", medico_id).eq("status", "pago").execute().data
    ate = max((_adicionar_mes(_d(l["vencimento"])) - timedelta(days=1) for l in linhas), default=None)
    db.get_client().table("medicos").update({"dora_pago_ate": ate.isoformat() if ate else None}).eq("id", medico_id).execute()
    return ate


def registrar_pagamento(pagamento: dict, estornado: bool = False) -> bool:
    """Processa uma cobrança da assinatura vinda do webhook/consulta do Asaas. Idempotente. True se reconheceu o médico."""
    sub = pagamento.get("subscription")
    if not sub:
        return False
    achado = db.get_client().table("medicos").select("id,nome,email").eq("dora_assinatura_id", sub).execute().data
    if not achado:
        print(f"[dora_assinatura] cobrança {pagamento.get('id')} de assinatura {sub} sem médico correspondente", flush=True)
        return False
    m = achado[0]
    c = db.get_client()
    pid = pagamento["id"]
    existente = c.table("dora_pagamentos").select("asaas_payment_id,status").eq("asaas_payment_id", pid).execute().data
    novo = False
    if estornado:
        if existente:
            c.table("dora_pagamentos").update({"status": "estornado"}).eq("asaas_payment_id", pid).execute()
    elif not existente:
        try:
            c.table("dora_pagamentos").insert({
                "asaas_payment_id": pid, "medico_id": m["id"], "assinatura_id": sub,
                "valor": float(pagamento.get("value") or Config.DORA_PRECO_MENSAL),
                "vencimento": str(pagamento.get("dueDate") or _hoje())[:10],
                "pago_em": datetime.utcnow().isoformat(), "status": "pago"}).execute()
            novo = True
        except Exception as e:  # chegada simultânea do mesmo aviso: a chave primária garante uma só linha
            if getattr(e, "pgcode", None) != "23505":
                raise
    ate = recalcular_pago_ate(m["id"])
    c.table("medicos").update({"dora_assinatura_status": "ativa" if (ate and ate >= _hoje()) else "aguardando"}).eq("id", m["id"]).execute()
    if ate and ate >= _hoje():
        if novo:  # pagou: Dora ON (e o médico já fica com a caixa "permitir" marcada; ele pode desmarcar)
            c.table("medicos").update({"dora_liberada": True, "dora_ativa": True}).eq("id", m["id"]).execute()
    else:
        expirar_vencidas(forcar=True)
    if novo and m.get("email"):
        try:
            from app.services import email_service
            email_service.enviar_email([m["email"]], "Dora ativa — pagamento confirmado",
                f"<div style='font-family:Arial'><h2 style='color:#1a3c5e'>Dora ativa</h2><p>Olá, {m['nome']}! Recebemos o pagamento da assinatura da Dora. "
                f"Ela agenda pacientes para você até <strong>{ate.strftime('%d/%m/%Y')}</strong>.</p></div>")
        except Exception as e:
            print(f"[dora_assinatura] e-mail de confirmação falhou: {e}", flush=True)
    return True


_ultima_expiracao = [0.0]


def expirar_vencidas(forcar: bool = False) -> int:
    """Desliga a Dora (OFF) de quem tem prazo pago vencido. Cada prazo é processado UMA vez (dora_expirado_ate): se o admin
    religar à mão depois, o sistema não desliga de novo. Roda sob demanda (busca da Dora, lista de clientes, painel)."""
    import time
    if not forcar and time.time() - _ultima_expiracao[0] < 300:
        return 0
    _ultima_expiracao[0] = time.time()
    n = 0
    try:
        c = db.get_client()
        for m in c.table("medicos").select("id,dora_liberada,dora_pago_ate,dora_expirado_ate").eq("dora_liberada", True).execute().data:
            ate = _d(m.get("dora_pago_ate"))
            if not ate or ate >= _hoje():
                continue
            ja = _d(m.get("dora_expirado_ate"))
            if ja and ja >= ate:
                continue
            c.table("medicos").update({"dora_liberada": False, "dora_expirado_ate": ate.isoformat()}).eq("id", m["id"]).execute()
            print(f"[dora_assinatura] prazo vencido em {ate}: Dora OFF para {m['id']}", flush=True)
            n += 1
    except Exception as e:  # coluna nova ainda não criada no banco etc.: nunca derruba a tela
        print(f"[dora_assinatura] expirar_vencidas ignorada: {e}", flush=True)
    return n


def assinatura_encerrada(subscription_id: str) -> None:
    db.get_client().table("medicos").update({"dora_assinatura_status": "cancelada"}).eq("dora_assinatura_id", subscription_id).execute()


def assinar(m: dict, forma: str) -> dict:
    """Cria a assinatura (ou reaproveita a pendente) e devolve o link seguro do Asaas para o médico pagar a 1ª cobrança."""
    if forma not in ("cartao", "pix"):
        raise AssinaturaErro("Escolha cartão ou Pix.")
    if m.get("dora_assinatura_id") and m.get("dora_assinatura_status") in ("ativa", "aguardando") and m.get("dora_assinatura_forma") == forma:
        cobs = asaas_client.cobrancas_da_assinatura(m["dora_assinatura_id"])
        pend = next((x for x in cobs if x.get("status") == "PENDING" and x.get("invoiceUrl")), None)
        if pend:
            return {"invoice_url": pend["invoiceUrl"], "reaproveitada": True}
        if m.get("dora_assinatura_status") == "ativa" and acesso_pago(m):
            raise AssinaturaErro("Você já tem uma assinatura ativa.")
    if m.get("dora_assinatura_id") and m.get("dora_assinatura_status") in ("ativa", "aguardando") and m.get("dora_assinatura_forma") != forma:
        try:
            asaas_client.cancelar_assinatura(m["dora_assinatura_id"])  # trocou a forma: encerra a anterior para não cobrar em duplicidade
        except Exception as e:
            raise AssinaturaErro(f"Não consegui trocar a forma de pagamento agora: {e}", 502)
    try:
        cliente = asaas_client.criar_ou_obter_cliente(m["nome"], m.get("telefone") or "", m["id"], m.get("cpf_cnpj"))
        sub = asaas_client.criar_assinatura(cliente, Config.DORA_PRECO_MENSAL, f"Dora — assinatura mensal — {m['nome']}", forma, m["id"])
        cobs = asaas_client.cobrancas_da_assinatura(sub["id"])
    except asaas_client.CpfCnpjObrigatorioError as e:
        raise AssinaturaErro(str(e))
    except Exception as e:
        raise AssinaturaErro(f"Não consegui criar a assinatura agora: {e}", 502)
    db.get_client().table("medicos").update({"dora_assinatura_id": sub["id"], "dora_assinatura_status": "aguardando",
                                              "dora_assinatura_forma": forma}).eq("id", m["id"]).execute()
    url = next((x.get("invoiceUrl") for x in cobs if x.get("invoiceUrl")), None) or sub.get("invoiceUrl")
    if not url:
        raise AssinaturaErro("Assinatura criada, mas o link de pagamento ainda não ficou pronto. Tente de novo em instantes.", 502)
    return {"invoice_url": url, "reaproveitada": False}


def cancelar(m: dict) -> None:
    """Cancela a renovação. O acesso continua até o último dia já pago."""
    if not m.get("dora_assinatura_id"):
        raise AssinaturaErro("Você não tem assinatura.")
    try:
        asaas_client.cancelar_assinatura(m["dora_assinatura_id"])
    except Exception as e:
        raise AssinaturaErro(f"Não consegui cancelar agora: {e}", 502)
    db.get_client().table("medicos").update({"dora_assinatura_status": "cancelada"}).eq("id", m["id"]).execute()


def sincronizar(m: dict) -> bool:
    """Plano B do webhook: consulta o Asaas e registra o que já foi pago."""
    if not m.get("dora_assinatura_id"):
        return False
    achou = False
    for p in asaas_client.cobrancas_da_assinatura(m["dora_assinatura_id"]):
        if p.get("status") in ("RECEIVED", "CONFIRMED", "RECEIVED_IN_CASH"):
            p = {**p, "subscription": m["dora_assinatura_id"]}
            registrar_pagamento(p)
            achou = True
    return achou


def resumo_para_painel(m: dict) -> dict:
    ate = _d(m.get("dora_pago_ate"))
    return {"preco": Config.DORA_PRECO_MENSAL, "cortesia": False, "ativa_paga": acesso_pago(m),
            "pago_ate": ate.strftime("%d/%m/%Y") if ate else None, "status": m.get("dora_assinatura_status"),
            "forma": m.get("dora_assinatura_forma"), "faltando": [x["rotulo"] for x in pendencias_dora(m)], "liberada": bool(m.get("dora_liberada"))}
