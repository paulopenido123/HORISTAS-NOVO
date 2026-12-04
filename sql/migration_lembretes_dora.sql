-- v154: lembrete de confirmação 24 h antes (Dora -> paciente, WhatsApp). Rode UMA vez no SQL Editor do Neon. Seguro rodar de novo.
alter table consultas_horista add column if not exists lembrete_enviado_em timestamptz;      -- quando a Dora enviou o lembrete (zera se a consulta for remarcada)
alter table consultas_horista add column if not exists confirmada_paciente_em timestamptz;   -- quando o paciente confirmou (zera se for remarcada)
create index if not exists idx_consultas_horista_lembrete on consultas_horista (data, horario) where status = 'agendada' and lembrete_enviado_em is null;
