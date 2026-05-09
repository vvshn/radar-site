#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# fetch-sealing-cert.sh — получить публичный сертификат контроллера Sealed Secrets
# для оффлайн-шифрования (без доступа к кластеру).
#
# Использование:
#   ./scripts/fetch-sealing-cert.sh > k8s/sealed-secrets/sealed-secrets-cert.pem
#   ./scripts/fetch-sealing-cert.sh -n sealed-secrets > cert.pem
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

NAMESPACE="sealed-secrets"
CONTROLLER_NAME="sealed-secrets-controller"

while [[ $# -gt 0 ]]; do
    case $1 in
        -n|--namespace) NAMESPACE="$2"; shift 2 ;;
        *) echo "Unknown option: $1"; exit 1 ;;
    esac
done

command -v kubeseal >/dev/null 2>&1 || { echo "ERROR: kubeseal not found"; exit 1; }

echo "Fetching sealing certificate from controller in namespace: $NAMESPACE" >&2
kubeseal --controller-name "$CONTROLLER_NAME" --controller-namespace "$NAMESPACE" --fetch-cert --cert-chain-ok
echo "# Sealed Secrets public certificate — namespace=$NAMESPACE" >&2
echo "# Fetched: $(date -u +%Y-%m-%dT%H:%M:%SZ)" >&2
