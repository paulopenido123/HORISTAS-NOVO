"""
Painel pessoal do médico (autenticado): ver saldo, histórico de
transações, e comprar créditos gerando um PIX via Asaas.
"""
from concurrent.futures import ThreadPoolExecutor
from flask import Blueprint, render_template, jsonify, request, session, redirect, url_for
from app.config import Config
from app.services import supabase_client as db
from app.services import creditos_service as creditos_db
from app.services import asaas_client
from app.services import modulos_service
from app.services import pacientes_service
from app.services import reserva_service
from app.services import relatorios_service
from app.extensions import limiter
from app.services.auth_service import requer_login_medico, medico_logado_id
from app.services.termo_service import requer_termo_aceito

medico_painel_bp = Blueprint("medico_painel", __name__)


@medico_painel_bp.route("/painel")
@requer_login_medico
@requer_termo_aceito
def painel():
    medico = db.get_medico_by_id(medico_logado_id())
    mid = medico["id"]
    # Velocidade (25/10/2026): estas consultas são independentes entre si.
    # Feitas uma depois da outra, cada ida ao banco (Neon, na nuvem) somava
    # sua latência e deixava o painel lento logo após o login; agora rodam
    # em paralelo (pool de conexões já comporta -- ver pg_query._get_pool).
    # Se uma falhar, o erro volta normalmente (.result()), igual a antes.
    with ThreadPoolExecutor(max_workers=4) as ex:
        f_saldo = ex.submit(creditos_db.obter_saldo, mid)
        f_horas = ex.submit(creditos_db.saldo_em_horas_medico, mid)
        f_trans = ex.submit(relatorios_service.historico_medico, mid)
        f_precos = ex.submit(creditos_db.obter_precos)
        f_pacotes = ex.submit(creditos_db.listar_pacotes_horas)
        f_notas = ex.submit(creditos_db.listar_pagamentos_com_nota_medico, mid)
        f_modulos = ex.submit(modulos_service.listar_modulos_visiveis, medico)
        f_reservas = ex.submit(db.listar_reservas_medico, mid)
        f_pacientes = ex.submit(pacientes_service.listar_pacientes_medico, mid)
        f_endereco = ex.submit(_endereco_lifemax)
        saldo = f_saldo.result()
        saldo_horas = f_horas.result()
        transacoes = f_trans.result()
        precos = f_precos.result()
        pacotes_horas = f_pacotes.result()
        notas_fiscais = f_notas.result()
        modulos = f_modulos.result()
        reservas = f_reservas.result()
        pacientes = f_pacientes.result()
        endereco_lifemax = f_endereco.result()
    horas_minimas = int(precos.get("horas_minimas", 1))
    preco_minimo = creditos_db.calcular_preco_horas(horas_minimas)
    campos_faltando = []
    if reserva_service.exige_dados_pessoais(medico):  # v116: cliente já liberado não é cobrado por dados
        campos_faltando = reserva_service._campos_pessoais_faltando(medico)
    try:
        from app.services import supabase_client as _db
        enderecos_consultorio = _db.mapa_endereco_por_consultorio()
    except Exception:
        enderecos_consultorio = {}
    dora_consultas, dora_por_reserva = [], {}
    if True:  # v132: quem já tem consultas da Dora as vê mesmo se a Dora estiver OFF (ex.: assinatura vencida)
        try:
            from app.services import agenda_horista_service as _ag
            dora_consultas = _ag.consultas_futuras_do_medico(mid)
            for c_ in dora_consultas:
                dora_por_reserva.setdefault(str(c_.get("reserva_id")), []).append(c_)
        except Exception as e:
            print(f"[painel] consultas da Dora ignoradas: {e}", flush=True)
    try:
        from app.services import dora_assinatura_service as _ad
        dora_pendencias = _ad.pendencias_dora(medico)
    except Exception:
        dora_pendencias = []
    dora_janelas = None  # v140: agenda por janela de consulta (só para quem usa a Dora)
    if medico.get("dora_contrato_aceito_em"):
        try:
            from app.services import agenda_horista_service as _ag2
            dora_janelas = _ag2.agenda_janelas(medico, reservas)
        except Exception as e:
            print(f"[painel] agenda por janelas ignorada: {e}", flush=True)
    return render_template("painel_medico.html", dora_janelas=dora_janelas, dora_pendencias=dora_pendencias, dora_consultas=dora_consultas, dora_quadro=sorted(dora_consultas, key=lambda c: str(c.get('criado_em') or ''), reverse=True)[:3], dora_por_reserva=dora_por_reserva,
                            enderecos_consultorio=enderecos_consultorio, medico=medico, saldo=saldo, saldo_horas=saldo_horas,
                            transacoes=transacoes, precos=precos,
                            horas_minimas=horas_minimas, preco_minimo=preco_minimo,
                            pacotes_horas=pacotes_horas,
                            notas_fiscais=notas_fiscais, modulos=modulos,
                            reservas=reservas, pacientes=pacientes,
                            pacientes_json=[{"id": p["id"], "nome": p["nome_completo"], "email": p.get("email") or "", "telefone": p.get("telefone") or ""}
                                            for p in pacientes],
                            campos_faltando=campos_faltando,
                            endereco_lifemax=endereco_lifemax)


def _endereco_lifemax() -> str:
    """Endereço exibido em "Reserva confirmada": o padrão cadastrado em Admin > Horas,
    ou Rua Gonçalves Dias, 82 enquanto ele não estiver configurado."""
    e = creditos_db.endereco_padrao_formatado()
    return "Rua Gonçalves Dias, 82" if e == "Endereço não configurado" else e


def _resolver_pacote_salas(body: dict):
    """Lê `pacote_horas` do corpo da requisição (compra de um pacote
    fechado de horas -- 6/12/24/48h, ver creditos_db.listar_pacotes_horas)
    e devolve (pacote_ou_None, valor_salas, erro_ou_None, status_http).
    Substituiu o campo livre "valor em R$" que existia antes (10/09/2026,
    pedido do Paulo) -- agora a venda de horas avulsas só acontece nesses
    4 blocos fechados, não mais em qualquer valor digitado pelo médico."""
    pacote_horas = body.get("pacote_horas")
    if not pacote_horas:
        return None, 0.0, None, None

    try:
        pacote_horas = int(pacote_horas)
    except (TypeError, ValueError):
        return None, 0.0, "Pacote de horas inválido.", 400

    pacote = creditos_db.obter_pacote_por_horas(pacote_horas)
    if not pacote:
        return None, 0.0, "Esse pacote de horas não existe (ou não está mais ativo).", 400
    return pacote, float(pacote["valor_total"]), None, None


@medico_painel_bp.route("/api/creditos/comprar", methods=["POST"])
@requer_login_medico
def comprar_creditos():
    body = request.get_json(force=True)
    medico = db.get_medico_by_id(medico_logado_id())

    pacote, valor_salas, erro, status_erro = _resolver_pacote_salas(body)
    if erro:
        return jsonify({"erro": erro}), status_erro

    valor = round(valor_salas, 2)
    if valor < 10:
        return jsonify({"erro": "O valor total mínimo para recarga é R$ 10,00."}), 400

    try:
        customer_id = asaas_client.criar_ou_obter_cliente(
            medico["nome"], medico.get("telefone") or "", medico["id"], medico.get("cpf_cnpj")
        )
        cobranca = asaas_client.criar_cobranca_pix(
            customer_id, valor, f"Créditos Lifemax — {medico['nome']}"
        )
        qrcode = asaas_client.obter_qrcode_pix(cobranca["id"])
    except asaas_client.CpfCnpjObrigatorioError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        return jsonify({"erro": f"Não consegui gerar o PIX agora: {e}"}), 502

    registro = creditos_db.criar_registro_pagamento(
        medico_id=medico["id"],
        asaas_payment_id=cobranca["id"],
        asaas_customer_id=customer_id,
        valor=valor,
        qr_code_base64=qrcode.get("encodedImage", ""),
        copia_e_cola=qrcode.get("payload", ""),
        valor_salas=valor_salas,
        horas_pacote=(pacote["horas"] if pacote else None),
    )

    return jsonify({
        "pagamento_id": registro["id"],
        "qr_code_base64": registro["qr_code_base64"],
        "copia_e_cola": registro["copia_e_cola"],
        "valor": valor,
    })


@medico_painel_bp.route("/api/creditos/comprar-cartao", methods=["POST"])
@requer_login_medico
def comprar_creditos_cartao():
    body = request.get_json(force=True)
    medico = db.get_medico_by_id(medico_logado_id())

    pacote, valor_salas, erro, status_erro = _resolver_pacote_salas(body)
    if erro:
        return jsonify({"erro": erro}), status_erro

    valor = round(valor_salas, 2)
    if valor < 10:
        return jsonify({"erro": "O valor total mínimo para recarga é R$ 10,00."}), 400

    max_parcelas = pacote["max_parcelas"] if pacote else 1
    try:
        parcelas = int(body.get("parcelas", 1) or 1)
    except (TypeError, ValueError):
        return jsonify({"erro": "Número de parcelas inválido."}), 400
    if parcelas < 1 or parcelas > max_parcelas:
        return jsonify({"erro": f"Esse pacote pode ser pago em até {max_parcelas}x no cartão."}), 400

    try:
        customer_id = asaas_client.criar_ou_obter_cliente(
            medico["nome"], medico.get("telefone") or "", medico["id"], medico.get("cpf_cnpj")
        )
        cobranca = asaas_client.criar_cobranca_cartao(
            customer_id, valor, f"Créditos Lifemax — {medico['nome']}", parcelas=parcelas
        )
    except asaas_client.CpfCnpjObrigatorioError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:
        return jsonify({"erro": f"Não consegui gerar a cobrança agora: {e}"}), 502

    registro = creditos_db.criar_registro_pagamento_cartao(
        medico_id=medico["id"],
        asaas_payment_id=cobranca["id"],
        asaas_customer_id=customer_id,
        valor=valor,
        invoice_url=cobranca.get("invoiceUrl", ""),
        valor_salas=valor_salas,
        horas_pacote=(pacote["horas"] if pacote else None),
        parcelas=parcelas,
    )

    return jsonify({
        "pagamento_id": registro["id"],
        "invoice_url": registro["invoice_url"],
        "valor": valor,
    })



@medico_painel_bp.route("/painel/dados-pessoais")
@requer_login_medico
@requer_termo_aceito
def pagina_dados_pessoais():
    medico = db.get_medico_by_id(medico_logado_id())
    # Pedido do Paulo em 24/09/2026 (item 4): pra tela saber se o
    # cadastro JÁ estava completo antes desta visita (e não disparar a
    # tela de "Parabéns" à toa se ele só entrar aqui pra corrigir um
    # campo depois de já estar tudo liberado) -- mesma checagem de
    # reserva_service._campos_pessoais_faltando usada em todo o resto do
    # sistema.
    cadastro_completo_inicial = not reserva_service._campos_pessoais_faltando(medico)
    from app.services import documentos_medico_service as docs_medico
    return render_template("painel_dados_pessoais.html", medico=medico, exige_obrigatorios=reserva_service.exige_dados_pessoais(medico),
                            cadastro_completo_inicial=cadastro_completo_inicial,
                            documento=docs_medico.obter_info(medico["id"]),
                            lana_definida=bool(medico.get("lana_senha_hash")),
                            lana_liberada=bool(medico.get("lana_liberada")) and Config.LANA_HABILITADA,
                            dora_liberada=bool(medico.get("dora_liberada")), dora_ativa=bool(medico.get("dora_ativa")),
                            dora=_dora_resumo(medico),
                            tempo_consulta_sel=__import__("app.services.agenda_horista_service", fromlist=["x"]).tempo_consulta_escolhido(medico),
                            termo_blocos=(None if medico.get("dora_contrato_aceito_em") else __import__("app.services.dora_contrato_service", fromlist=["x"]).blocos(
                                __import__("app.services.dora_contrato_service", fromlist=["x"]).montar_texto(medico))),
                            dora_campos_vermelhos=[i for x in __import__("app.services.dora_assinatura_service", fromlist=["x"]).pendencias_dora(medico) for i in x["campos"]])


@medico_painel_bp.route("/api/perfil/contrato/enviar", methods=["POST"])
@requer_login_medico
def enviar_contrato_assinatura():
    """v101: gera o contrato do médico e o envia para assinatura digital (Autentique). Devolve o link, se houver."""
    from app.services import autentique_service
    try:
        r = autentique_service.enviar_contrato(medico_logado_id())
    except (ValueError, autentique_service.AutentiqueErro) as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"link": r["link"], "novo": r["novo"]})


@medico_painel_bp.route("/api/perfil/contrato/reenviar", methods=["POST"])
@requer_login_medico
@limiter.limit("20 per hour")
def reenviar_contrato_assinatura():
    """v108: reenvia o e-mail "Assinar contrato" (quantas vezes o médico pedir)."""
    from app.services import autentique_service
    try:
        r = autentique_service.reenviar_contrato(medico_logado_id())
    except (ValueError, autentique_service.AutentiqueErro) as e:
        return jsonify({"erro": str(e)}), 400
    if r["enviado_sistema"] or r["enviado_autentique"]:
        msg = f"Enviamos o e-mail \"Assinar contrato\" para {r['email']}. Confira também a caixa de spam."
    else:
        if not r.get("smtp_configurado"):
            msg = ("Não consegui enviar o e-mail agora (o envio de e-mails do sistema ainda não está configurado), "
                   "mas você pode assinar pelo botão abaixo.")
        else:
            msg = "Não consegui enviar o e-mail agora, mas você pode assinar pelo botão abaixo. Tente reenviar em alguns minutos."
    return jsonify({"resultado": msg, "link": r["link"], "email_enviado": bool(r["enviado_sistema"] or r["enviado_autentique"])})


@medico_painel_bp.route("/api/perfil/contrato/verificar", methods=["POST"])
@requer_login_medico
def verificar_contrato_assinatura():
    """v101: botão "Já assinei": consulta a Autentique e, se assinou, libera a parte do contrato."""
    from app.services import autentique_service
    try:
        r = autentique_service.atualizar_status(medico_logado_id())
    except autentique_service.AutentiqueErro as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify(r)


@medico_painel_bp.route("/api/perfil/documento", methods=["POST"])
@requer_login_medico
def enviar_documento_medico():
    """v100: o médico envia (ou substitui) o documento de identidade/profissional. Só o
    administrador consegue abrir o arquivo; o médico vê apenas que já enviou e quando."""
    from app.services import documentos_medico_service as docs_medico
    arquivo = request.files.get("arquivo")
    if arquivo is None:
        return jsonify({"erro": "Escolha um arquivo para enviar."}), 400
    dados = arquivo.read(docs_medico.TAMANHO_MAXIMO + 1)
    medico_id = medico_logado_id()
    try:
        info = docs_medico.salvar(medico_id, arquivo.filename or "", dados)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    try:
        from app.services import notificacoes_operacionais_service as notif_op
        medico = db.get_medico_by_id(medico_id)
        situacao = "acesso JÁ liberado" if medico.get("autorizado") else "AGUARDANDO LIBERAÇÃO (aparece em Admin > Clientes > Aguardando liberação)"
        contato = " · ".join(x for x in [medico.get("telefone"), medico.get("email")] if x)
        notif_op.avisar_admins(f"📄 {medico['nome']} enviou o documento de identificação. {situacao}. Contato: {contato or '—'}. Veja em Admin > Clientes.")
    except Exception as e:
        print(f"[documento_medico] Aviso aos admins falhou: {e}")
    return jsonify({"resultado": "Documento enviado com sucesso.", "nome_arquivo": info["nome_arquivo"]})


@medico_painel_bp.route("/api/perfil/senha-lana", methods=["POST"])
@requer_login_medico
def salvar_senha_lana():
    """v129: o médico cria/troca a 'senha da Lana' (WhatsApp). Exige a senha do site para confirmar que é ele."""
    from app.services import lana_service, auth_service
    body = request.get_json(force=True) or {}
    m = db.get_medico_by_id(medico_logado_id())
    if not m.get("lana_liberada") or not Config.LANA_HABILITADA:
        return jsonify({"erro": "Recurso não disponível para este cadastro."}), 403
    if not auth_service.verificar_senha(body.get("senha_site", ""), m.get("senha_hash")):
        return jsonify({"erro": "Senha do site incorreta."}), 400
    nova = body.get("nova_senha", "")
    if nova != body.get("confirmacao", ""):
        return jsonify({"erro": "A confirmação não confere com a senha da Lana."}), 400
    if not (m.get("telefone") or "").strip():
        return jsonify({"erro": "Cadastre seu telefone (WhatsApp) em Dados pessoais antes: a Lana identifica você por ele."}), 400
    try:
        lana_service.definir_senha(m["id"], nova)
    except lana_service.LanaErro as e:
        return jsonify({"erro": e.msg}), 400
    return jsonify({"resultado": "Senha da Lana salva."})


@medico_painel_bp.route("/painel/consultas-dora")
@requer_login_medico
@requer_termo_aceito
def pagina_consultas_dora():
    """v130: agenda simples de pacientes marcados pela Dora. Só existe para quem o admin liberou a Dora (senão, 404)."""
    from flask import abort
    from app.services import agenda_horista_service as ag
    medico = db.get_medico_by_id(medico_logado_id())
    if not medico.get("dora_liberada") and not ag.listar_do_medico(medico["id"]):
        abort(404)
    consultas = ag.listar_do_medico(medico["id"])
    novas_ids = {c["id"] for c in consultas if c.get("visto_em") is None and c["status"] == "agendada"}
    try:
        ag.marcar_vistas(medico["id"])
    except Exception as e:
        print(f"[painel] marcar vistas falhou: {e}", flush=True)
    cons = {c["id"]: c for c in db.get_client().table("consultorios").select("id,nome,andar").execute().data}
    hoje = ag.agora_brt().date().isoformat()
    for c in consultas:
        c["sala"] = (cons.get(c.get("consultorio_id")) or {}).get("nome")
        c["data_s"] = str(c["data"])[:10]
        c["hora_s"] = str(c["horario"])[:5]
        c["futura"] = c["data_s"] >= hoje and c["status"] == "agendada"
        c["nova"] = c["id"] in novas_ids
    from app.services import dora_assinatura_service as _ass
    return render_template("painel_consultas_dora.html", medico=medico, consultas=consultas, dora=_ass.resumo_para_painel(medico))


@medico_painel_bp.route("/api/consultas-dora/<consulta_id>/horarios", methods=["GET"])
@requer_login_medico
def horarios_para_alterar_consulta_dora(consulta_id):
    from app.services import agenda_horista_service as ag
    medico = db.get_medico_by_id(medico_logado_id())
    return jsonify({"horarios": [{k: x[k] for k in ("data", "horario", "sala")} for x in ag.horarios_livres(medico["id"])[:80]]})


@medico_painel_bp.route("/api/consultas-dora/<consulta_id>/alterar", methods=["POST"])
@requer_login_medico
def alterar_consulta_dora(consulta_id):
    from app.services import agenda_horista_service as ag
    medico = db.get_medico_by_id(medico_logado_id())
    b = request.get_json(force=True) or {}
    try:
        p = ag.alterar_horario_pelo_medico(consulta_id, medico["id"], b.get("data", ""), b.get("horario", ""))
    except ag.AgendaErro as e:
        return jsonify({"erro": e.msg}), e.status
    return jsonify({"resultado": f"Horário alterado. Ligue agora para {p['paciente_nome']} no telefone {p['paciente_telefone']} para avisar.",
                    **p})


@medico_painel_bp.route("/api/consultas-dora/<consulta_id>/cancelar", methods=["POST"])
@requer_login_medico
def cancelar_consulta_dora(consulta_id):
    from app.services import agenda_horista_service as ag
    medico = db.get_medico_by_id(medico_logado_id())
    try:
        ag.cancelar_pelo_medico(consulta_id, medico["id"])
    except ag.AgendaErro as e:
        return jsonify({"erro": e.msg}), e.status
    r_ = db.get_client().table("consultas_horista").select("paciente_nome,paciente_telefone").eq("id", consulta_id).execute().data
    p_ = r_[0] if r_ else {}
    return jsonify({"resultado": f"Consulta cancelada. Ligue para {p_.get('paciente_nome', 'o paciente')} no telefone {p_.get('paciente_telefone', '')} para avisar.",
                    **p_})


def _dora_resumo(medico: dict):
    from app.services import dora_assinatura_service as ass
    return ass.resumo_para_painel(medico)


@medico_painel_bp.route("/api/perfil/dora-contrato/senha", methods=["POST"])
@requer_login_medico
@limiter.limit("20 per hour")
def dora_contrato_gerar_senha():
    """v139: gera a senha INDIVIDUAL do termo da Dora (aparece uma vez na tela do médico; no banco fica só o hash)."""
    from app.services import dora_contrato_service as ct
    m = db.get_medico_by_id(medico_logado_id())
    try:
        return jsonify(ct.gerar_senha(m))
    except ct.ContratoErro as e:
        return jsonify({"erro": e.msg}), e.status


@medico_painel_bp.route("/api/perfil/dora-contrato/aceitar", methods=["POST"])
@requer_login_medico
@limiter.limit("30 per hour")
def dora_contrato_aceitar():
    """v139: o médico cola a senha do termo e clica "Iniciar o uso da Dora": grava o aceite (texto, data/hora, IP) e liga a Dora."""
    from app.services import dora_contrato_service as ct
    m = db.get_medico_by_id(medico_logado_id())
    senha = (request.get_json(force=True, silent=True) or {}).get("senha", "")
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()
    try:
        r = ct.aceitar(m, senha, ip, request.headers.get("User-Agent", ""))
    except ct.ContratoErro as e:
        return jsonify({"erro": e.msg}), e.status
    return jsonify({"resultado": "Pronto! A Dora já pode agendar na sua agenda.", **r})


@medico_painel_bp.route("/painel/dora-manual")
@requer_login_medico
def dora_manual():
    """v139: manual da Dora (termos e condições resumidos para o dia a dia)."""
    from app.services import dora_contrato_service as ct
    medico = db.get_medico_by_id(medico_logado_id())
    return render_template("dora_manual.html", medico=medico, limite=ct.LIMITE_CANCELAMENTOS_MES, situacao=ct.situacao_cancelamentos(medico),
                           dora=ct.resumo(medico))


@medico_painel_bp.route("/painel/dora-termo")
@requer_login_medico
def dora_termo_aceito():
    """v139: o termo que o médico aceitou, com data/hora do aceite."""
    from flask import abort
    from app.services import dora_contrato_service as ct
    medico = db.get_medico_by_id(medico_logado_id())
    c = ct.contrato_aceito(medico["id"])
    if not c:
        abort(404)
    return render_template("dora_termo.html", blocos=ct.blocos(c["texto"]), aceito_em=ct.resumo(medico)["aceito_em"], versao=c.get("versao"),
                           voltar=url_for("medico_painel.pagina_dados_pessoais"), titulo_extra="")


@medico_painel_bp.route("/painel/dora-horarios")
@requer_login_medico
@requer_termo_aceito
def pagina_dora_horarios():
    """v139: o médico confere/atualiza quais janelas das suas reservas já têm paciente (a Dora só oferece as demais)."""
    from flask import abort
    from app.services import agenda_horista_service as ag
    medico = db.get_medico_by_id(medico_logado_id())
    if not medico.get("dora_contrato_aceito_em"):
        abort(404)
    return render_template("dora_horarios.html", medico=medico, reservas=ag.reservas_futuras_com_janelas(medico["id"]))


def _so_dora(medico):
    return bool(medico and medico.get("dora_contrato_aceito_em"))


@medico_painel_bp.route("/api/dora-agenda/janelas-livres", methods=["GET"])
@requer_login_medico
def api_dora_janelas_livres():
    """v140: horários (das reservas futuras do médico) ainda sem paciente -- lista do "Cadastrar o seu paciente"."""
    from app.services import agenda_horista_service as ag
    medico = db.get_medico_by_id(medico_logado_id())
    if not _so_dora(medico):
        return jsonify({"janelas": []})
    return jsonify({"janelas": ag.janelas_livres_do_medico(medico["id"]), "duracao_min": ag.duracao_consulta_min(medico)})


@medico_painel_bp.route("/api/dora-agenda/anexar", methods=["POST"])
@requer_login_medico
def api_dora_anexar():
    from app.services import agenda_horista_service as ag
    medico = db.get_medico_by_id(medico_logado_id())
    if not _so_dora(medico):
        return jsonify({"erro": "Disponível só para quem usa a Dora."}), 403
    b = request.get_json(force=True, silent=True) or {}
    try:
        r = ag.anexar_paciente(medico["id"], b.get("reserva_id", ""), b.get("horario", ""), b.get("paciente_id", ""))
    except ag.AgendaErro as e:
        return jsonify({"erro": e.msg}), e.status
    return jsonify({"resultado": "Paciente colocado no horário.", **r})


@medico_painel_bp.route("/api/dora-agenda/soltar", methods=["POST"])
@requer_login_medico
def api_dora_soltar():
    from app.services import agenda_horista_service as ag
    medico = db.get_medico_by_id(medico_logado_id())
    if not _so_dora(medico):
        return jsonify({"erro": "Disponível só para quem usa a Dora."}), 403
    b = request.get_json(force=True, silent=True) or {}
    try:
        r = ag.soltar_janela(medico["id"], b.get("reserva_id", ""), b.get("horario", ""))
    except ag.AgendaErro as e:
        return jsonify({"erro": e.msg}), e.status
    return jsonify({"resultado": "Horário liberado.", **r})


@medico_painel_bp.route("/api/dora-horarios/<reserva_id>", methods=["GET", "POST"])
@requer_login_medico
def api_dora_horarios(reserva_id):
    from app.services import agenda_horista_service as ag
    medico = db.get_medico_by_id(medico_logado_id())
    if not medico.get("dora_contrato_aceito_em"):
        return jsonify({"erro": "Disponível só para quem usa a Dora."}), 403
    try:
        if request.method == "POST":
            return jsonify({**ag.salvar_ocupadas(medico["id"], reserva_id, (request.get_json(force=True, silent=True) or {}).get("ocupadas") or []),
                            "resultado": "Horários salvos."})
        return jsonify(ag.janelas_da_reserva(medico["id"], reserva_id))
    except ag.AgendaErro as e:
        return jsonify({"erro": e.msg}), e.status


@medico_painel_bp.route("/api/perfil/dora", methods=["POST"])
@requer_login_medico
def salvar_opcao_dora():
    """v129: o médico (só se o admin liberou a Dora) escolhe se quer que a Dora agende/remarque/cancele consultas dele."""
    m = db.get_medico_by_id(medico_logado_id())
    ativa = bool((request.get_json(force=True) or {}).get("ativa"))
    db.get_client().table("medicos").update({"dora_ativa": ativa}).eq("id", m["id"]).execute()
    return jsonify({"resultado": "Opção salva.", "ativa": ativa})


@medico_painel_bp.route("/api/perfil/dados-pessoais", methods=["POST"])
@requer_login_medico
def salvar_dados_pessoais():
    body = request.get_json(force=True)
    if isinstance(body, dict) and "tempo_consulta" in body:  # v153: só "", 20, 30 ou 60 minutos
        _t = str(body.get("tempo_consulta") or "").strip()
        if _t:
            from app.services import agenda_horista_service as _agt
            body["tempo_consulta"] = f"{_agt._snap_duracao(''.join(ch for ch in _t if ch.isdigit()) or 30)} minutos"
        else:
            body["tempo_consulta"] = ""
    # v106: não grava enquanto faltar algum campo obrigatório (considera o que já está salvo + o que veio agora).
    atual = db.get_medico_by_id(medico_logado_id()) or {}
    combinado = {**atual, **{k: v for k, v in (body or {}).items() if k in atual or k in dict((c, 1) for _, c in reserva_service._CAMPOS_OBRIGATORIOS_PARA_RESERVAR)}}
    faltando = [(rot, campo) for rot, campo in reserva_service._CAMPOS_OBRIGATORIOS_PARA_RESERVAR
                if not str(combinado.get(campo) or "").strip()]
    from app.services import documentos_medico_service as docs_medico
    exige = reserva_service.exige_dados_pessoais(atual)
    if not exige:  # v116: cliente já liberado salva livremente, sem campos nem documento obrigatórios
        faltando = []
    sem_documento = False  # v152: documento de identidade não é mais exigido (nem enviado) pelo cliente
    if faltando or sem_documento:
        nomes = [r for r, _ in faltando] + (["documento de identidade"] if sem_documento else [])
        return jsonify({"erro": "Para salvar, preencha os campos em vermelho" + (" e anexe o documento de identidade" if sem_documento else "")
                                + " (faltam: " + ", ".join(nomes) + ").",
                        "campos_faltando": [c for _, c in faltando], "documento_faltando": sem_documento}), 400
    try:
        medico = creditos_db.atualizar_dados_pessoais(medico_logado_id(), body)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    # Item 4 (pedido do Paulo em 24/09/2026): devolve se o cadastro ficou
    # completo (o suficiente pra reservar) DEPOIS deste salvamento -- o
    # front usa isso pra decidir se mostra a tela de "Parabéns" (só na
    # transição de incompleto -> completo, ver painel_dados_pessoais.html).
    cadastro_completo = not reserva_service._campos_pessoais_faltando(medico)
    return jsonify({"resultado": "Dados salvos com sucesso.", "medico": medico,
                     "cadastro_completo": cadastro_completo})


@medico_painel_bp.route("/painel/agenda")
@requer_login_medico
@requer_termo_aceito
def pagina_minha_agenda():
    """"Minha agenda" deixou de ser uma tela à parte (pedido do Paulo em
    11/09/2026) -- agora ela aparece direto no topo do /painel. Mantém
    essa rota só como redirecionamento (algum favorito/link antigo pode
    apontar pra cá), em vez de simplesmente derrubar a URL com um 404."""
    return redirect(url_for("medico_painel.painel"))


@medico_painel_bp.route("/manual")
@requer_login_medico
def manual():
    """Botão "Manual" (sob o logo): manual do cliente como página. Os pacotes de horas vêm do
    banco, então a tabela de preços nunca fica desatualizada. Ao mudar o sistema, atualizar
    também templates/manual_cliente.html (e o PDF static/docs, enviado no e-mail de acesso)."""
    return render_template("manual_cliente.html", pacotes_horas=creditos_db.listar_pacotes_horas())


@medico_painel_bp.route("/painel/pacientes")
@requer_login_medico
@requer_termo_aceito
def pagina_pacientes_cadastrados():
    """Botão "Pacientes cadastrados" -- pedido do Paulo em 11/09/2026:
    lista, numa planilha, a ficha completa de cada paciente que esse
    médico cadastrou, com um botão "Editar dados" por linha."""
    medico = db.get_medico_by_id(medico_logado_id())
    pacientes = pacientes_service.listar_pacientes_medico(medico["id"])
    return render_template("painel_pacientes.html", medico=medico, pacientes=pacientes)


@medico_painel_bp.route("/api/pacientes", methods=["POST"])
@requer_login_medico
def criar_paciente():
    """Botão "Cadastre o seu paciente" do painel -- cria uma ficha nova.
    Recebe JSON com qualquer subconjunto de pacientes_service.CAMPOS_PACIENTE
    (o formulário manda todos os campos preenchidos de uma vez)."""
    body = request.get_json(force=True)
    try:
        paciente = pacientes_service.criar_paciente(medico_logado_id(), body)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"resultado": "Paciente cadastrado com sucesso.", "paciente": paciente})


@medico_painel_bp.route("/api/pacientes/<paciente_id>", methods=["POST"])
@requer_login_medico
def atualizar_paciente(paciente_id):
    """Botão "Editar dados" da tela "Pacientes cadastrados"."""
    body = request.get_json(force=True)
    try:
        paciente = pacientes_service.atualizar_paciente(paciente_id, medico_logado_id(), body)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify({"resultado": "Dados do paciente salvos com sucesso.", "paciente": paciente})


@medico_painel_bp.route("/api/reservas/<reserva_id>/confirmacao-previa", methods=["GET"])
@requer_login_medico
def confirmacao_previa(reserva_id):
    """Mensagem padrão do e-mail de confirmação (tela "Enviar e-mail de
    confirmação" da Minha agenda). `paciente_id` opcional: só personaliza a
    saudação com o nome; `horario` opcional: texto digitado pelo médico."""
    nome = None
    paciente_id = (request.args.get("paciente_id") or "").strip()
    if paciente_id:
        p = pacientes_service.get_paciente_by_id(paciente_id)
        if p and p["medico_id"] == medico_logado_id():
            nome = p["nome_completo"]
    try:
        return jsonify(reserva_service.montar_confirmacao_consulta(
            reserva_id, medico_logado_id(), nome, request.args.get("horario")))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400


@medico_painel_bp.route("/api/reservas/<reserva_id>/enviar-confirmacao", methods=["POST"])
@requer_login_medico
def enviar_confirmacao(reserva_id):
    body = request.get_json(force=True)
    try:
        resultado = reserva_service.enviar_confirmacao_consulta(
            reserva_id, medico_logado_id(), (body.get("paciente_id") or "").strip(),
            mensagem=body.get("mensagem"), horario=body.get("horario"))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    if not resultado["enviado"]:
        return jsonify({"erro": "Não consegui enviar o e-mail agora (o envio de e-mail -- SMTP_*/EMAIL_FROM -- "
                                "ainda não está configurado neste sistema)."}), 400
    return jsonify({"resultado": f"E-mail enviado para {resultado['email']}."})


@medico_painel_bp.route("/api/perfil/cpf-cnpj", methods=["POST"])
@requer_login_medico
def atualizar_cpf_cnpj():
    body = request.get_json(force=True)
    valor = (body.get("cpf_cnpj") or "").strip()

    # remove tudo que não for dígito para validar o tamanho
    apenas_digitos = "".join(c for c in valor if c.isdigit())
    if len(apenas_digitos) not in (11, 14):  # 11 = CPF, 14 = CNPJ
        return jsonify({"erro": "CPF deve ter 11 dígitos ou CNPJ 14 dígitos."}), 400

    creditos_db.atualizar_cpf_cnpj(medico_logado_id(), valor)
    return jsonify({"resultado": "CPF/CNPJ salvo com sucesso."})


@medico_painel_bp.route("/api/perfil/crm", methods=["POST"])
@requer_login_medico
def atualizar_crm():
    body = request.get_json(force=True)
    valor = (body.get("crm") or "").strip()

    if not valor:
        return jsonify({"erro": "Informe o número do CRM/Correspondente."}), 400

    creditos_db.atualizar_crm(medico_logado_id(), valor)
    return jsonify({"resultado": "CRM/Correspondente salvo com sucesso."})


@medico_painel_bp.route("/api/creditos/status/<pagamento_id>")
@requer_login_medico
def status_pagamento(pagamento_id):
    pagamento = creditos_db.obter_pagamento_por_id(pagamento_id)
    if not pagamento or pagamento["medico_id"] != medico_logado_id():
        return jsonify({"erro": "Pagamento não encontrado."}), 404

    # fallback: se por algum motivo o webhook do Asaas ainda não chegou,
    # consultamos o status direto na API (o médico pode estar com a tela
    # de QR code aberta esperando)
    if pagamento["status"] == "pendente":
        try:
            info_asaas = asaas_client.consultar_pagamento(pagamento["asaas_payment_id"])
            if info_asaas.get("status") in ("RECEIVED", "CONFIRMED"):
                from app.routes.webhooks_asaas import confirmar_pagamento_e_creditar
                confirmar_pagamento_e_creditar(pagamento["asaas_payment_id"])
                pagamento = creditos_db.obter_pagamento_por_id(pagamento_id)
        except Exception:
            pass  # não quebra a tela do médico se a consulta falhar

    saldo_atual = creditos_db.obter_saldo(medico_logado_id())
    return jsonify({"status": pagamento["status"], "saldo_atual": saldo_atual})
