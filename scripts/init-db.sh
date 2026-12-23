#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres \
     --set=app_password="$APP_PASSWORD" --set=fhir_password="$FHIR_PASSWORD" <<'SQL'
CREATE ROLE worklist LOGIN PASSWORD :'app_password';
CREATE ROLE fhir LOGIN PASSWORD :'fhir_password';
CREATE DATABASE worklist OWNER worklist;
CREATE DATABASE fhir OWNER fhir;
REVOKE ALL ON DATABASE fhir FROM PUBLIC;
REVOKE ALL ON DATABASE worklist FROM PUBLIC;
GRANT CONNECT ON DATABASE fhir TO fhir;
GRANT CONNECT ON DATABASE worklist TO worklist;
SQL
