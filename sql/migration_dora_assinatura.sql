-- v131: DORA POR ASSINATURA (R$ 49/mês via Asaas) para médicos horistas + dados do aviso ao médico.
-- Rode UMA vez no SQL Editor do Neon (depois de migration_lana.sql e migration_agenda_dora.sql). Seguro rodar de novo.
alter table medicos add column if not exists dora_cortesia boolean not null default false;   -- admin libera sem cobrança (testes/parcerias)
alter table medicos add column if not exists dora_assinatura_id text;                        -- id da assinatura no Asaas (sub_...)
alter table medicos add column if not exists dora_assinatura_status text;                    -- aguardando | ativa | cancelada
alter table medicos add column if not exists dora_assinatura_forma text;                     -- cartao | pix
alter table medicos add column if not exists dora_pago_ate date;                             -- último dia coberto pelos pagamentos

-- Cada cobrança mensal paga (idempotente pelo id do pagamento no Asaas).
create table if not exists dora_pagamentos (
    asaas_payment_id text primary key,
    medico_id uuid not null references medicos(id) on delete cascade,
    assinatura_id text,
    valor numeric(10,2) not null,
    vencimento date not null,
    pago_em timestamptz,
    status text not null default 'pago' check (status in ('pago','estornado')),
    criado_em timestamptz not null default now()
);
create index if not exists idx_dora_pagamentos_medico on dora_pagamentos (medico_id, vencimento desc);
alter table dora_pagamentos enable row level security;

-- Consulta marcada pela Dora: aviso em vermelho no painel até o médico ver; paciente ciente; endereço informado.
alter table consultas_horista add column if not exists visto_em timestamptz;
alter table consultas_horista add column if not exists ciente_atendimento boolean not null default false;
alter table consultas_horista add column if not exists endereco text;
