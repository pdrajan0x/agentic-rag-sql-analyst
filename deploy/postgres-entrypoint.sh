#!/usr/bin/env bash
set -Eeuo pipefail
source /usr/local/bin/docker-entrypoint.sh

if [[ "$1" != postgres ]] || _pg_want_help "$@"; then
    exec docker-entrypoint.sh "$@"
fi

docker_setup_env
docker_create_db_directories
if [[ "$(id -u)" == 0 ]]; then
    exec gosu postgres analyst-postgres "$@"
fi

if [[ -z "$DATABASE_ALREADY_EXISTS" ]]; then
    docker_verify_minimum_env
    docker_error_old_databases
    docker_init_database_dir
    pg_setup_hba_conf "$@"
fi

# Apply the release through the local socket before PostgreSQL listens on the network.
export PGPASSWORD="${POSTGRES_PASSWORD}"
docker_temp_server_start "$@"
trap 'docker_temp_server_stop' EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
docker_setup_db
python -m deploy.railway_database
docker_temp_server_stop
trap - EXIT TERM INT
unset PGPASSWORD
exec "$@"
