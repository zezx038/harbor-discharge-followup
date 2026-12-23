CREATE TABLE IF NOT EXISTS staff (
    username text PRIMARY KEY, password_hash text NOT NULL,
    failed int NOT NULL DEFAULT 0, locked_until timestamptz
);
CREATE TABLE IF NOT EXISTS sessions (
    token text PRIMARY KEY, username text REFERENCES staff NOT NULL,
    csrf text NOT NULL, expires timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS patients (
    id text PRIMARY KEY, facility text NOT NULL, mrn text NOT NULL, label text NOT NULL,
    deceased boolean NOT NULL DEFAULT false, UNIQUE(facility,mrn)
);
CREATE TABLE IF NOT EXISTS episodes (
    id bigserial PRIMARY KEY, patient text NOT NULL REFERENCES patients,
    visit text NOT NULL, state text NOT NULL CHECK (state IN
      ('open','review','unreachable','coordination','readmitted','contacted','closed','deceased','cancelled')),
    received timestamptz NOT NULL, discharged date, target date, due date, workday date,
    late boolean NOT NULL DEFAULT false, policy jsonb NOT NULL, attempts int NOT NULL DEFAULT 0,
    disposition text NOT NULL, version int NOT NULL DEFAULT 1, UNIQUE(patient,visit)
);
CREATE TABLE IF NOT EXISTS messages (
    facility text NOT NULL, message_id text NOT NULL, digest text NOT NULL,
    mrn text NOT NULL, visit text NOT NULL, kind text NOT NULL,
    received timestamptz NOT NULL, issue text, episode bigint REFERENCES episodes,
    PRIMARY KEY(facility,message_id)
);
CREATE TABLE IF NOT EXISTS history (
    id bigserial PRIMARY KEY, stamp timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor text NOT NULL, event text NOT NULL, episode bigint REFERENCES episodes, details jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS history_episode ON history(episode,id);
CREATE INDEX IF NOT EXISTS episode_queue ON episodes(state,due);
CREATE OR REPLACE FUNCTION reject_history_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'History is append only'; END $$;
DO $$ BEGIN
 IF NOT EXISTS (SELECT FROM pg_trigger WHERE tgrelid = 'history'::regclass AND tgname = 'immutable_history') THEN
    CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE OR TRUNCATE ON history
      FOR EACH STATEMENT EXECUTE FUNCTION reject_history_mutation();
 END IF;
END $$;
CREATE TABLE IF NOT EXISTS admissions (
    patient text NOT NULL REFERENCES patients, visit text NOT NULL, admitted date NOT NULL,
    PRIMARY KEY(patient,visit)
);

ALTER TABLE messages ADD COLUMN IF NOT EXISTS disputed_admission date;
CREATE INDEX IF NOT EXISTS open_notices ON messages(facility,mrn,visit) WHERE issue IS NOT NULL;
