-- PUSH-01B: PostgreSQL. Executar exclusivamente em banco isolado antes da homologacao.
-- DDL transacional, sem alteracao de tabelas existentes salvo trigger em agendamentos.
BEGIN;
CREATE TABLE bs_push_config (
  barbearia_id integer PRIMARY KEY REFERENCES barbearias(id) ON DELETE CASCADE,
  ativo boolean NOT NULL DEFAULT false,
  fuso text NOT NULL,
  lembrete24 boolean NOT NULL DEFAULT true,
  lembrete1 boolean NOT NULL DEFAULT true
);
CREATE TABLE bs_push_suporte (
  id integer PRIMARY KEY CHECK (id=1),
  whatsapp varchar(13) NOT NULL DEFAULT ''
);
INSERT INTO bs_push_suporte(id) VALUES (1);
CREATE TABLE bs_push_dispositivos (
  id bigserial PRIMARY KEY,
  endpoint_hash char(64) UNIQUE NOT NULL,
  dados_cifrados text NOT NULL,
  tipo text NOT NULL CHECK (tipo IN ('equipe','cliente','reserva')),
  dono varchar(100) NOT NULL,
  barbearia_id integer REFERENCES barbearias(id) ON DELETE CASCADE,
  titular_id integer,
  ativo boolean NOT NULL DEFAULT true,
  atualizado_em timestamptz NOT NULL DEFAULT now(),
  CHECK ((tipo='reserva' AND barbearia_id IS NULL AND titular_id IS NULL)
    OR (tipo IN ('equipe','cliente') AND barbearia_id IS NOT NULL AND titular_id IS NOT NULL))
);
CREATE INDEX bs_push_dispositivos_titular ON bs_push_dispositivos(barbearia_id,tipo,titular_id) WHERE ativo;
CREATE TABLE bs_push_reservas (
  barbearia_id integer NOT NULL REFERENCES barbearias(id) ON DELETE CASCADE,
  agendamento_id integer NOT NULL,
  cliente_id integer NOT NULL,
  dispositivo_id bigint NOT NULL REFERENCES bs_push_dispositivos(id) ON DELETE CASCADE,
  PRIMARY KEY (barbearia_id,agendamento_id)
);
CREATE INDEX bs_push_reservas_dispositivo ON bs_push_reservas(dispositivo_id);
CREATE TABLE bs_push_agenda_estado (
  agendamento_id integer PRIMARY KEY,
  barbearia_id integer NOT NULL REFERENCES barbearias(id) ON DELETE CASCADE,
  cliente_id integer,
  barbeiro_id integer,
  inicio timestamp without time zone NOT NULL,
  status text NOT NULL,
  evento text NOT NULL,
  versao bigint NOT NULL DEFAULT 1,
  ocorrido_em timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX bs_push_agenda_estado_inicio ON bs_push_agenda_estado(inicio);
CREATE INDEX bs_push_agenda_estado_ocorrencia ON bs_push_agenda_estado(ocorrido_em);
CREATE TABLE bs_push_avisos (
  id bigserial PRIMARY KEY,
  barbearia_id integer NOT NULL REFERENCES barbearias(id) ON DELETE CASCADE,
  mensagem varchar(500) NOT NULL,
  criado_em timestamptz NOT NULL DEFAULT now(),
  expira_em timestamptz NOT NULL DEFAULT now()+interval '24 hours'
);
CREATE INDEX bs_push_avisos_barbearia ON bs_push_avisos(barbearia_id,criado_em DESC);
CREATE TABLE bs_push_entregas (
  id bigserial PRIMARY KEY,
  chave text UNIQUE NOT NULL,
  barbearia_id integer NOT NULL REFERENCES barbearias(id) ON DELETE CASCADE,
  dispositivo_id bigint NOT NULL REFERENCES bs_push_dispositivos(id) ON DELETE CASCADE,
  agendamento_id integer,
  versao bigint,
  aviso_id bigint REFERENCES bs_push_avisos(id) ON DELETE CASCADE,
  tipo text NOT NULL,
  estado text NOT NULL DEFAULT 'PENDENTE' CHECK (estado IN ('PENDENTE','PROCESSANDO','REPETIR','ACEITO','FALHOU','EXPIRADO','INVALIDADO','INSCRICAO_INVALIDA')),
  tentativas integer NOT NULL DEFAULT 0,
  criado_em timestamptz NOT NULL DEFAULT now(),
  expira_em timestamptz NOT NULL,
  proxima_tentativa timestamptz NOT NULL DEFAULT now(),
  lease text,
  lease_ate timestamptz,
  codigo_http integer,
  CHECK ((agendamento_id IS NOT NULL AND versao IS NOT NULL AND aviso_id IS NULL) OR
         (aviso_id IS NOT NULL AND agendamento_id IS NULL AND versao IS NULL))
);
CREATE INDEX bs_push_entregas_fila ON bs_push_entregas(estado,proxima_tentativa,lease_ate);
CREATE INDEX bs_push_entregas_barbearia ON bs_push_entregas(barbearia_id,criado_em DESC);

CREATE FUNCTION bs_push_registrar_agenda() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ev text; st text;
BEGIN
  IF TG_OP = 'DELETE' THEN
    DELETE FROM bs_push_agenda_estado WHERE agendamento_id=OLD.id AND barbearia_id=OLD.barbearia_id;
    DELETE FROM bs_push_reservas WHERE agendamento_id=OLD.id AND barbearia_id=OLD.barbearia_id;
    RETURN OLD;
  END IF;
  -- Barbearias que nao habilitaram o canal nao geram novos registros.
  -- Estado anterior ainda e atualizado para invalidar tarefas quando necessario.
  IF NOT EXISTS (SELECT 1 FROM bs_push_config WHERE barbearia_id=NEW.barbearia_id AND ativo)
     AND NOT EXISTS (SELECT 1 FROM bs_push_agenda_estado WHERE agendamento_id=NEW.id) THEN
    RETURN NEW;
  END IF;
  st := lower(coalesce(NEW.status,''));
  IF TG_OP = 'INSERT' THEN
    ev := CASE WHEN st IN ('agendado','confirmado','reagendado') THEN 'CRIADO' ELSE 'INVALIDADO' END;
  ELSE
    IF ROW(NEW.barbearia_id,NEW.cliente_id,NEW.barbeiro_id,NEW.data_hora_inicio,NEW.status)
       IS NOT DISTINCT FROM ROW(OLD.barbearia_id,OLD.cliente_id,OLD.barbeiro_id,OLD.data_hora_inicio,OLD.status) THEN
      RETURN NEW;
    END IF;
    ev := CASE WHEN st='cancelado' THEN 'CANCELADO'
      WHEN st NOT IN ('agendado','confirmado','reagendado') THEN 'INVALIDADO'
      WHEN ROW(NEW.barbearia_id,NEW.cliente_id,NEW.barbeiro_id,NEW.data_hora_inicio)
         IS DISTINCT FROM ROW(OLD.barbearia_id,OLD.cliente_id,OLD.barbeiro_id,OLD.data_hora_inicio) THEN 'REAGENDADO'
      WHEN st='confirmado' THEN 'CONFIRMADO'
      WHEN st='reagendado' THEN 'REAGENDADO' ELSE 'CRIADO' END;
    IF NEW.barbearia_id IS DISTINCT FROM OLD.barbearia_id OR NEW.cliente_id IS DISTINCT FROM OLD.cliente_id THEN
      DELETE FROM bs_push_reservas WHERE agendamento_id=OLD.id AND barbearia_id=OLD.barbearia_id;
    END IF;
  END IF;
  -- Apenas eventos posteriores a instalacao. Nenhum acesso a rede, nunca.
  INSERT INTO bs_push_agenda_estado(agendamento_id,barbearia_id,cliente_id,barbeiro_id,inicio,status,evento)
  VALUES(NEW.id,NEW.barbearia_id,NEW.cliente_id,NEW.barbeiro_id,NEW.data_hora_inicio,st,ev)
  ON CONFLICT (agendamento_id) DO UPDATE SET barbearia_id=EXCLUDED.barbearia_id,
    cliente_id=EXCLUDED.cliente_id,barbeiro_id=EXCLUDED.barbeiro_id,inicio=EXCLUDED.inicio,
    status=EXCLUDED.status,evento=EXCLUDED.evento,versao=bs_push_agenda_estado.versao+1,ocorrido_em=clock_timestamp();
  RETURN NEW;
EXCEPTION WHEN OTHERS THEN
  -- Falha no canal opcional nao pode impedir o agendamento. O worker
  -- compara o estado capturado com a agenda real antes de qualquer envio.
  RAISE WARNING 'BARBSIST_PUSH_CAPTURA_FALHOU SQLSTATE=%', SQLSTATE;
  IF TG_OP='DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER bs_push_agenda_capture AFTER INSERT OR UPDATE OF barbearia_id,cliente_id,barbeiro_id,data_hora_inicio,status OR DELETE
  ON agendamentos FOR EACH ROW EXECUTE FUNCTION bs_push_registrar_agenda();
COMMIT;
