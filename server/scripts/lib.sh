# Shared helpers for server/scripts/*.sh (sourced, not executed).
# Overridable (tests use them): MTF_ENV_FILE, MTF_COMPOSE_FILES (space separated, relative to server/), MTF_PROJECT
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MTF_ENV_FILE="${MTF_ENV_FILE:-$SERVER_DIR/.env}"

compose() {
  local args=(--project-directory "$SERVER_DIR" --env-file "$MTF_ENV_FILE")
  local f
  for f in $MTF_COMPOSE_FILES; do
    case "$f" in /*) args+=(-f "$f") ;; *) args+=(-f "$SERVER_DIR/$f") ;; esac
  done
  [ -n "${MTF_PROJECT:-}" ] && args+=(-p "$MTF_PROJECT")
  docker compose "${args[@]}" "$@"
}

die() { echo "error: $*" >&2; exit 1; }

# Value of KEY in the env file (last occurrence, inline comment stripped)
env_get() {
  sed -n "s/^$1=//p" "$MTF_ENV_FILE" 2>/dev/null | tail -n1 | sed 's/[[:space:]]\{1,\}#.*$//; s/^"\(.*\)"$/\1/'
}

MTF_COMPOSE_FILES="${MTF_COMPOSE_FILES:-compose.yaml}"
# Optional HTTPS mode: MTF_HTTPS=1 in .env adds the HTTPS site (compose.https.yaml)
case "$(env_get MTF_HTTPS)" in
  1|on|true|yes) case " $MTF_COMPOSE_FILES " in *" compose.https.yaml "*) ;; *) MTF_COMPOSE_FILES="$MTF_COMPOSE_FILES compose.https.yaml" ;; esac ;;
esac

psql_db() {
  compose exec -T db psql -v ON_ERROR_STOP=1 -U mtf -d mtf -qtAX "$@"
}
