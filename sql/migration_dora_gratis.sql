-- v139: DORA GRÁTIS com Termo de Adesão (aceite com senha individual) + horários ocupados por paciente.
-- Rode UMA vez no SQL Editor do Neon (depois de migration_dora_expiracao.sql). Seguro rodar de novo.
-- O sistema continua funcionando se este SQL ainda não tiver sido rodado (só a Dora gratuita fica indisponível).

alter table medicos add column if not exists dora_contrato_id uuid;
alter table medicos add column if not exists dora_contrato_aceito_em timestamptz;

-- Cada termo gerado (guarda o texto exato que o médico leu, a senha só em hash, e a data/hora do aceite).
create table if not exists dora_contratos (
    id uuid primary key default uuid_generate_v4(),
    medico_id uuid not null references medicos(id) on delete cascade,
    versao text not null,
    texto text not null,                       -- texto integral do termo, já com nome/CPF do médico
    nome text,
    cpf text,
    senha_hash text,                           -- senha individual do termo (nunca guardada em claro)
    senha_gerada_em timestamptz,
    status text not null default 'pendente' check (status in ('pendente','aceito','substituido')),
    aceito_em timestamptz,
    aceito_ip text,
    aceito_agente text,
    criado_em timestamptz not null default now()
);
create index if not exists idx_dora_contratos_medico on dora_contratos (medico_id, criado_em desc);
alter table dora_contratos enable row level security;

-- Janelas de consulta que o médico marcou como "já tenho paciente" (a Dora NÃO oferece esses horários).
create table if not exists horista_slots_ocupados (
    id uuid primary key default uuid_generate_v4(),
    medico_id uuid not null references medicos(id) on delete cascade,
    data date not null,
    horario time not null,                     -- início da janela (ex.: 08:00, 08:30)
    criado_em timestamptz not null default now()
);
create unique index if not exists uq_horista_slots_ocupados on horista_slots_ocupados (medico_id, data, horario);
alter table horista_slots_ocupados enable row level security;
