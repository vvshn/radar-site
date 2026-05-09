#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# seal-secrets.sh — шифрование K8s Secret в SealedSecret с помощью kubeseal.
#
# Зависимости:
#   - kubectl (доступ к кластеру с Sealed Secrets Controller)
#   - kubeseal (https://github.com/bitnami-labs/sealed-secrets#kubeseal)
#
# Использование:
#   ./scripts/seal-secrets.sh                    # интерактивный режим
#   ./scripts/seal-secrets.sh -n radar           # указать namespace
#   ./scripts/seal-secrets.sh -c /path/to/cert   # оффлайн с сертификатом
#
# Секреты, которые будут запечатаны:
#   - SECRET_KEY
#   - POSTGRES_PASSWORD  ( DATABASE_URL )
#   - REDIS_PASSWORD     ( REDIS_URL )
#   - TELEGRAM_BOT_TOKEN (опционально)
#   - TELEGRAM_CHAT_ID   (опционально)
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SEALED_DIR="$PROJECT_ROOT/k8s/sealed-secrets"

NAMESPACE="radar"
CERT_FILE=""
SCOPE="strict"
OUTPUT_DIR="$SEALED_DIR"

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Encrypt Kubernetes Secrets into SealedSecrets using kubeseal.

Options:
  -n, --namespace NS    Target namespace (default: radar)
  -c, --cert FILE       Use certificate file instead of cluster
  -s, --scope SCOPE     Sealing scope: strict|namespace-wide|cluster-wide (default: strict)
  -o, --output DIR      Output directory (default: k8s/sealed-secrets)
  -h, --help            Show this help message

Examples:
  # Interactive — reads from cluster
  $(basename "$0")

  # Offline with saved certificate
  $(basename "$0") -c sealed-secrets-cert.pem -n radar

  # Cluster-wide scope (SealedSecret works in any namespace)
  $(basename "$0") --scope cluster-wide
EOF
}

while [[ $# -gt 0 ]]; do
    case $1 in
        -n|--namespace)  NAMESPACE="$2"; shift 2 ;;
        -c|--cert)       CERT_FILE="$2"; shift 2 ;;
        -s|--scope)      SCOPE="$2"; shift 2 ;;
        -o|--output)     OUTPUT_DIR="$2"; shift 2 ;;
        -h|--help)       usage; exit 0 ;;
        *)               echo "Unknown option: $1"; usage; exit 1 ;;
    esac
done

command -v kubeseal >/dev/null 2>&1 || { echo "ERROR: kubeseal not found. Install: https://github.com/bitnami-labs/sealed-secrets#kubeseal"; exit 1; }

KUBESEAL_FLAGS=(--format yaml)
if [[ -n "$CERT_FILE" ]]; then
    KUBESEAL_FLAGS+=(--cert "$CERT_FILE")
fi

case "$SCOPE" in
    strict)         ;;
    namespace-wide) KUBESEAL_FLAGS+=(--scope namespace-wide) ;;
    cluster-wide)   KUBESEAL_FLAGS+=(--scope cluster-wide) ;;
    *) echo "ERROR: Unknown scope '$SCOPE'. Use: strict|namespace-wide|cluster-wide"; exit 1 ;;
esac

mkdir -p "$OUTPUT_DIR"

echo "═══════════════════════════════════════════════════════════"
echo "  Sealed Secrets Generator"
echo "  Namespace: $NAMESPACE"
echo "  Scope:     $SCOPE"
echo "  Output:    $OUTPUT_DIR"
echo "═══════════════════════════════════════════════════════════"
echo ""

prompt_secret() {
    local name="$1"
    local required="$2"
    local prompt_msg="$3"
    local value

    if [[ "$required" == "true" ]]; then
        read -r -p "$prompt_msg: " value
        if [[ -z "$value" ]]; then
            echo "ERROR: $name is required"
            exit 1
        fi
    else
        read -r -p "$prompt_msg (leave empty to skip): " value
    fi

    echo "$value"
}

read -r -p "SECRET_KEY (or press Enter to generate): " SECRET_KEY
if [[ -z "$SECRET_KEY" ]]; then
    SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")
    echo "  Generated: $SECRET_KEY"
fi

read -r -p "POSTGRES_PASSWORD: " POSTGRES_PASSWORD
if [[ -z "$POSTGRES_PASSWORD" ]]; then
    echo "ERROR: POSTGRES_PASSWORD is required"
    exit 1
fi

read -r -p "POSTGRES_HOST [localhost]: " POSTGRES_HOST
POSTGRES_HOST="${POSTGRES_HOST:-localhost}"

read -r -p "POSTGRES_PORT [5432]: " POSTGRES_PORT
POSTGRES_PORT="${POSTGRES_PORT:-5432}"

read -r -p "POSTGRES_DB [radar]: " POSTGRES_DB
POSTGRES_DB="${POSTGRES_DB:-radar}"

read -r -p "POSTGRES_USER [radar]: " POSTGRES_USER
POSTGRES_USER="${POSTGRES_USER:-radar}"

DATABASE_URL="postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@${POSTGRES_HOST}:${POSTGRES_PORT}/${POSTGRES_DB}"

read -r -p "REDIS_PASSWORD (leave empty if no auth): " REDIS_PASSWORD
if [[ -n "$REDIS_PASSWORD" ]]; then
    read -r -p "REDIS_HOST [localhost]: " REDIS_HOST
    REDIS_HOST="${REDIS_HOST:-localhost}"
    read -r -p "REDIS_PORT [6379]: " REDIS_PORT
    REDIS_PORT="${REDIS_PORT:-6379}"
    REDIS_URL="redis://:${REDIS_PASSWORD}@${REDIS_HOST}:${REDIS_PORT}/0"
else
    REDIS_URL=""
fi

read -r -p "TELEGRAM_BOT_TOKEN (leave empty to skip): " TELEGRAM_BOT_TOKEN
read -r -p "TELEGRAM_CHAT_ID (leave empty to skip): " TELEGRAM_CHAT_ID

echo ""
echo "Creating sealed secrets..."

TMPDIR_SEAL=$(mktemp -d)
trap 'rm -rf "$TMPDIR_SEAL"' EXIT

SECRET_NAME="radar-secret"

kubectl create secret generic "$SECRET_NAME" \
    --namespace "$NAMESPACE" \
    --from-literal=SECRET_KEY="$SECRET_KEY" \
    --from-literal=DATABASE_URL="$DATABASE_URL" \
    --from-literal=POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
    $( [[ -n "$REDIS_PASSWORD" ]] && echo "--from-literal=REDIS_PASSWORD=$REDIS_PASSWORD" ) \
    $( [[ -n "$REDIS_URL" ]] && echo "--from-literal=REDIS_URL=$REDIS_URL" ) \
    $( [[ -n "$TELEGRAM_BOT_TOKEN" ]] && echo "--from-literal=TELEGRAM_BOT_TOKEN=$TELEGRAM_BOT_TOKEN" ) \
    $( [[ -n "$TELEGRAM_CHAT_ID" ]] && echo "--from-literal=TELEGRAM_CHAT_ID=$TELEGRAM_CHAT_ID" ) \
    --dry-run=client -o yaml > "$TMPDIR_SEAL/secret.yaml"

kubeseal "${KUBESEAL_FLAGS[@]}" < "$TMPDIR_SEAL/secret.yaml" > "$OUTPUT_DIR/radar-secret-sealed.yaml"

if [[ "$SCOPE" == "strict" ]]; then
    sed -i.bak "s/  name: radar-secret/  name: radar-secret\n  namespace: $NAMESPACE/" "$OUTPUT_DIR/radar-secret-sealed.yaml" 2>/dev/null || \
    sed -i '' "s/  name: radar-secret/  name: radar-secret\n  namespace: $NAMESPACE/" "$OUTPUT_DIR/radar-secret-sealed.yaml"
fi

rm -f "$OUTPUT_DIR/radar-secret-sealed.yaml.bak"

echo ""
echo "✓ Sealed secret created: $OUTPUT_DIR/radar-secret-sealed.yaml"
echo ""
echo "Next steps:"
echo "  1. Review: cat $OUTPUT_DIR/radar-secret-sealed.yaml"
echo "  2. Commit: git add $OUTPUT_DIR/radar-secret-sealed.yaml && git commit -m 'seal: update radar secrets'"
echo "  3. Apply:  kubectl apply -f $OUTPUT_DIR/radar-secret-sealed.yaml"
echo ""
echo "IMPORTANT: The original plaintext values are NOT stored anywhere."
echo "           Only the SealedSecret (encrypted) is committed to Git."
