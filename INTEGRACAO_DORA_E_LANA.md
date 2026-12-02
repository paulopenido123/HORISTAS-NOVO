# Integração da Dora com o sistema de Horistas (v131)

Lana está SUSPENDIDA. Só a Dora (pacientes) integra agora.

## Conexão
- Base: `https://horistas-novo.onrender.com/api/dora/` — cabeçalho com a mesma `DORA_API_KEY` já usada.
- Endpoints de horista (todos retornam 404 genérico se o médico não puder agendar — a Dora NÃO deve explicar motivo nem citar o nome):
  - `GET horista/buscar?nome=` (mín. 4 letras; devolve id, nome, tem_horarios, `atendimento`)
  - `GET horista/horarios?medico_id&de&ate` (devolve horários + `endereco`)
  - `POST horista/agendar` {medico_id, data, horario, paciente_nome, paciente_telefone, **paciente_ciente**, **endereco_confirmado**}
  - `GET horista/consultas?paciente_telefone=` · `POST horista/cancelar` · `POST horista/remarcar`
  - `GET horista/avisos-pendentes` + `POST horista/avisos/<id>/feito` (consulta alterada/cancelada pelo médico: a Dora avisa o paciente; fora da janela de 24h do WhatsApp usar template aprovado)

## Bloco de regras para colar no prompt da Dora (sistema mãe, UM prompt só)
```
MÉDICOS HORISTAS (sistema Horistas):
1. NUNCA ofereça, liste ou cite médicos horistas, nem por especialidade. Só ofereça os médicos exclusivos/de turno do Lifedoctor.
2. Só procure um horista se o PACIENTE disser o nome dele. Use horista/buscar. Se não retornar nada, diga apenas que não há agenda disponível com esse profissional pela Dora — sem dar motivo e sem confirmar que o médico existe no sistema.
3. Se houver horários, informe-os, peça o NOME COMPLETO do paciente e confirme o telefone.
4. Antes de agendar, leia o campo `atendimento` (convênios/formas de pagamento) e confirme que o paciente sabe como o médico atende (particular/plano). Só então envie paciente_ciente=true.
5. Confirme o ENDEREÇO retornado pelo sistema (salas acima de 1.200 ficam na Av. Barão Homem de Melo, 4500; as demais na Rua Gonçalves Dias, 82) e envie endereco_confirmado=true só depois do paciente confirmar.
6. Depois de agendar, repita dia, hora, médico e endereço. O médico é avisado em vermelho no painel e por e-mail.
7. Remarcar/cancelar: peça o telefone do paciente e use horista/remarcar ou horista/cancelar. Máx. 3 consultas futuras por telefone.
8. Periodicamente (ou por tarefa) consulte horista/avisos-pendentes e avise o paciente quando o médico alterar horário (o médico vai ligar para ele) ou cancelar; marque como feito.
9. Se o sistema responder 400 falta_ciencia/falta_endereco, peça a confirmação ao paciente e tente de novo.
```

## Quem está liberado
Só médicos com: liberado pelo admin (botão Dora na página do médico) + caixa ativada pelo médico + especialidade e forma de atendimento preenchidas + assinatura paga (R$ 49/mês) e valor da consulta particular preenchido.

## Pendências
- Prompt único adaptado: PROMPT_DORA_UNICO_v131.txt (reenviar ao sistema mãe e criar as 7 ferramentas *_horista).
- Webhook do Asaas precisa incluir PAYMENT_* e SUBSCRIPTION_DELETED/INACTIVATED.
