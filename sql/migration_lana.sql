-- v129: LANA (assistente de WhatsApp) atende médicos neste sistema.
-- O médico cria uma "senha da Lana" em Meus dados; a Lana só libera disponibilidade/reserva depois de conferi-la.
-- Rode UMA vez no SQL Editor do Neon. Seguro rodar de novo (não apaga nada).
alter table medicos add column if not exists lana_senha_hash text;
alter table medicos add column if not exists lana_senha_definida_em timestamptz;
alter table medicos add column if not exists lana_tentativas integer not null default 0;
alter table medicos add column if not exists lana_bloqueado_ate timestamptz;

-- Liberação pelo ADMINISTRADOR (todos começam NÃO liberados; sem liberação o médico não vê nada disso no painel e a Lana/Dora o recusam).
alter table medicos add column if not exists lana_liberada boolean not null default false;
alter table medicos add column if not exists dora_liberada boolean not null default false;
-- Escolha do próprio médico (só possível se o admin liberou a Dora): quer que a Dora agende/remarque/cancele consultas dele.
alter table medicos add column if not exists dora_ativa boolean not null default false;

-- Códigos de 6 dígitos enviados por e-mail (só para o e-mail já cadastrado) quando o médico esquece a senha da Lana.
create table if not exists lana_codigos_senha (
    id uuid primary key default uuid_generate_v4(),
    medico_id uuid not null references medicos(id) on delete cascade,
    codigo_hash text not null,
    expira_em timestamptz not null,
    tentativas integer not null default 0,
    usado_em timestamptz,
    criado_em timestamptz not null default now()
);
create index if not exists idx_lana_codigos_medico on lana_codigos_senha (medico_id, criado_em desc);
alter table lana_codigos_senha enable row level security;

-- Registro de tudo que a Lana faz em nome de um médico (identificações, bloqueios, reservas).
create table if not exists lana_acoes (
    id bigserial primary key,
    criado_em timestamptz not null default now(),
    medico_id uuid,
    acao text not null,
    detalhe text
);
create index if not exists idx_lana_acoes_criado on lana_acoes (criado_em desc);
alter table lana_acoes enable row level security;
