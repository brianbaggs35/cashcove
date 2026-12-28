#!/usr/bin/env bash
# Gets a Let's Encrypt certificate for CASHCOVE_SERVER_NAME, or renews the one it got before,
# proving you own the name with a DNS record that certbot adds through IONOS's API. It puts the
# certificate in ./certs and restarts Cashcove if Cashcove is still serving an older one. Safe to
# run every day: certbot only asks for a new certificate when the current one is close to
# expiring. See docs/certificates.md.
set -euo pipefail

readonly IMAGE=cashcove-certbot
readonly STATE=.letsencrypt
readonly CREDENTIALS="$STATE/ionos.ini"
# Where certbot's container sees $STATE.
readonly MOUNT=/letsencrypt
# The certificate and key Cashcove reads when it starts, and the certificate it's serving now.
readonly CERT=certs/fullchain.pem
readonly KEY=certs/privkey.pem
readonly SERVED_CERT=/run/cashcove/tls/cert.pem
dry_run=0
force=0

usage() {
    cat <<'EOF'
Usage: scripts/renew-cert.sh [--dry-run] [--force]

  --dry-run  Check the IONOS key and the DNS challenge against Let's Encrypt's test servers,
             without saving a certificate or touching Cashcove.
  --force    Get a new certificate even if the current one isn't close to expiring.

The first run asks for your IONOS API key and keeps it in .letsencrypt/ionos.ini.
EOF
    return 0
}

die() {
    local message="$1"
    printf 'renew-cert: %s\n' "$message" >&2
    exit 1
}

log() {
    local message="$1"
    printf 'renew-cert: %s\n' "$message"
    return 0
}

# The name in the CASHCOVE_SERVER_NAME environment variable, or else in .env, in the same way
# docker compose reads it. .env is read as text, never run.
server_name() {
    local name="${CASHCOVE_SERVER_NAME:-}"
    if [[ -z "$name" && -f .env ]]; then
        name="$(sed -n 's/^[[:space:]]*CASHCOVE_SERVER_NAME[[:space:]]*=[[:space:]]*//p' .env |
            tail -n 1 | sed -e 's/[[:space:]]*#.*$//' -e 's/[[:space:]]*$//' \
            -e "s/^[\"']\(.*\)[\"']\$/\1/")"
    fi
    printf '%s' "$name" | tr '[:upper:]' '[:lower:]'
    return 0
}

# A real domain name, so an IP address or "localhost" is refused before certbot sees it.
check_name() {
    local name="$1"
    local label='[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?'
    [[ -n "$name" ]] || die "set CASHCOVE_SERVER_NAME in .env to the name you browse to"
    [[ "$name" =~ ^($label\.)+[a-z]{2,63}$ ]] ||
        die "'$name' isn't a domain name Let's Encrypt can certify"
    return 0
}

# Only the characters IONOS keys are made of, so nothing typed can add a line to the file.
check_key_part() {
    local label="$1" value="$2"
    [[ "$value" =~ ^[A-Za-z0-9._~+/=-]+$ ]] ||
        die "the IONOS $label is empty or has characters a key can't have"
    return 0
}

# Writes the key certbot reads, readable only by you.
save_credentials() {
    local prefix="$1" secret="$2"
    local endpoint="${IONOS_API_ENDPOINT:-https://api.hosting.ionos.com}"
    check_key_part prefix "$prefix"
    check_key_part secret "$secret"
    printf 'dns_ionos_prefix = %s\ndns_ionos_secret = %s\ndns_ionos_endpoint = %s\n' \
        "$prefix" "$secret" "$endpoint" >"$CREDENTIALS"
    chmod 600 "$CREDENTIALS"
    return 0
}

# The key from the environment, else the one saved before, else asked for.
prepare_credentials() {
    local prefix="${IONOS_API_PREFIX:-}" secret="${IONOS_API_SECRET:-}"
    if [[ -n "$prefix" || -n "$secret" ]]; then
        save_credentials "$prefix" "$secret"
    elif [[ ! -s "$CREDENTIALS" ]]; then
        [[ -t 0 ]] || die "no IONOS key: set IONOS_API_PREFIX and IONOS_API_SECRET, or run me by hand once"
        log "Create a key at https://developer.hosting.ionos.com/docs/getstarted (it has a prefix and a secret)."
        read -r -p 'IONOS API key prefix: ' prefix
        read -r -s -p 'IONOS API key secret (hidden): ' secret
        printf '\n'
        save_credentials "$prefix" "$secret"
        log "Saved the key in $CREDENTIALS."
    fi
    return 0
}

# Rebuilt once a week for Alpine's security fixes. If that fails, such as when a package mirror
# is down, the image from before still gets the certificate.
build_image() {
    local week
    week="$(date -u +%G-%V)"
    log "Building the certbot image."
    if ! docker build --quiet --tag "$IMAGE" --build-arg "APK_REFRESH=$week" docker/certbot >/dev/null; then
        docker image inspect "$IMAGE" >/dev/null 2>&1 || die "the certbot image didn't build"
        log "It didn't build, so the one from before is used."
    fi
    return 0
}

run_certbot() {
    local name="$1" email="${CASHCOVE_CERT_EMAIL:-}" status=0
    local -a options=(
        certonly --non-interactive --agree-tos --keep-until-expiring
        --cert-name "$name" --domain "$name"
        --authenticator dns-ionos --dns-ionos-credentials "$MOUNT/ionos.ini"
        --dns-ionos-propagation-seconds "${CASHCOVE_CERT_DNS_WAIT:-120}"
        --config-dir "$MOUNT/config" --work-dir "$MOUNT/work" --logs-dir "$MOUNT/logs"
    )
    if [[ -n "$email" ]]; then
        options+=(--email "$email")
    else
        options+=(--register-unsafely-without-email)
    fi
    [[ -n "${CASHCOVE_CERT_ACME_SERVER:-}" ]] && options+=(--server "$CASHCOVE_CERT_ACME_SERVER")
    [[ "$dry_run" -eq 1 ]] && options+=(--dry-run)
    [[ "$force" -eq 1 ]] && options+=(--force-renewal)
    # As you, not root, so the files it writes in .letsencrypt are yours.
    docker run --rm --user "$(id -u):$(id -g)" --read-only --tmpfs /tmp --env HOME=/tmp \
        --cap-drop ALL --security-opt no-new-privileges \
        --volume "$PWD/$STATE:$MOUNT" "$IMAGE" "${options[@]}" || status=$?
    return "$status"
}

# Copies a file into ./certs under its own name in one step, so nginx never sees half of it.
install_file() {
    local source="$1" target="$2" mode="$3"
    cp "$source" "$target.new"
    chmod "$mode" "$target.new"
    mv -f "$target.new" "$target"
    return 0
}

install_certificate() {
    local live="$1"
    local chain="$live/fullchain.pem" key="$live/privkey.pem"
    [[ -s "$chain" && -s "$key" ]] ||
        die "certbot reported success but there's no certificate in $live"
    if cmp -s "$chain" "$CERT" && cmp -s "$key" "$KEY"; then
        log "The certificate in ./certs is already the newest one."
    else
        mkdir -p certs
        install_file "$key" "$KEY" 600
        install_file "$chain" "$CERT" 644
        log "Installed the new certificate in ./certs."
    fi
    return 0
}

# Cashcove copies ./certs when it starts, so it has to restart to use a new certificate.
restart_if_stale() {
    local running served
    running="$(docker compose ps --status running --quiet cashcove)"
    if [[ -z "$running" ]]; then
        log "Cashcove isn't running; it will use the certificate when it starts."
        return 0
    fi
    served="$(docker compose exec -T cashcove cat "$SERVED_CERT")"
    if [[ "$served" != "$(cat "$CERT")" ]]; then
        log "Restarting Cashcove to use the certificate."
        docker compose restart cashcove
    fi
    return 0
}

main() {
    local name option
    while [[ $# -gt 0 ]]; do
        option="$1"
        case "$option" in
            --dry-run) dry_run=1 ;;
            --force) force=1 ;;
            -h | --help)
                usage
                return 0
                ;;
            *)
                usage >&2
                return 2
                ;;
        esac
        shift
    done

    cd "$(dirname "$0")/.."
    command -v docker >/dev/null || die "docker isn't installed or isn't on the PATH"
    name="$(server_name)"
    check_name "$name"

    # Everything written from here on, keys included, is readable only by you.
    umask 077
    mkdir -p "$STATE/config" "$STATE/work" "$STATE/logs"
    chmod 700 "$STATE"
    prepare_credentials

    build_image
    log "Asking Let's Encrypt for $name. Waiting for the DNS record takes a couple of minutes."
    run_certbot "$name" ||
        die "certbot failed; the details are in $STATE/logs/letsencrypt.log.
If IONOS refused the key, delete $CREDENTIALS and run this again to type it anew."

    if [[ "$dry_run" -eq 1 ]]; then
        log "The dry run passed. Run without --dry-run to get the certificate."
        return 0
    fi
    install_certificate "$STATE/config/live/$name"
    restart_if_stale
    if command -v openssl >/dev/null; then
        log "Valid until $(openssl x509 -noout -enddate -in "$CERT" | cut -d= -f2)."
    fi
    return 0
}

main "$@"
