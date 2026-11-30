-- v130: AGENDA SIMPLES DE PACIENTES para médicos horistas liberados pelo administrador (a Dora agenda dentro das horas
-- de consultório que o médico JÁ reservou). Rode UMA vez no SQL Editor do Neon (depois de migration_lana.sql). Seguro rodar de novo.
create table if not exists consultas_horista (
    id uuid primary key default uuid_generate_v4(),
    medico_id uuid not null references medicos(id) on delete cascade,
    reserva_id uuid references reservas(id) on delete set null,
    consultorio_id uuid,
    data date not null,
    horario time not null,
    duracao_min integer not null default 30,
    paciente_nome text not null,
    paciente_telefone text not null,
    status text not null default 'agendada' check (status in ('agendada','cancelada')),
    origem text not null default 'dora',
    cancelado_por text,                       -- 'paciente' | 'medico' | 'sala' (a reserva do consultório foi cancelada)
    aviso_paciente_pendente boolean not null default false,  -- a Dora ainda precisa avisar o paciente do cancelamento
    criado_em timestamptz not null default now(),
    atualizado_em timestamptz not null default now()
);
create unique index if not exists uq_consultas_horista_horario on consultas_horista (medico_id, data, horario) where status = 'agendada';
create index if not exists idx_consultas_horista_paciente on consultas_horista (paciente_telefone, data);
create index if not exists idx_consultas_horista_medico on consultas_horista (medico_id, data);
alter table consultas_horista enable row level security;
