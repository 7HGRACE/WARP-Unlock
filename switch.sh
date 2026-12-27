#!/usr/bin/env bash
# Reconnect WARP until Netflix is available, then keep watching.
#
# All settings are environment variables:
#   WG_IF=wg REGION=sg ./switch.sh
#   TELEGRAM_TOKEN=... TELEGRAM_CHAT_ID=... NODE_NAME=vps1 ./switch.sh
#
# Reconnecting does not guarantee a different IP address or region.
set -uo pipefail

WG_IF="${WG_IF:-wg}"
# Two-letter country code, for example us or sg. Empty accepts any region.
REGION="${REGION:-}"
NODE_NAME="${NODE_NAME:-$(uname -n)}"
TELEGRAM_TOKEN="${TELEGRAM_TOKEN:-}"
TELEGRAM_CHAT_ID="${TELEGRAM_CHAT_ID:-}"
CHECK_INTERVAL="${CHECK_INTERVAL:-120}"
# The wait after a reconnect doubles from RETRY_MIN up to RETRY_MAX seconds.
RETRY_MIN="${RETRY_MIN:-10}"
RETRY_MAX="${RETRY_MAX:-600}"

USER_AGENT="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"

log() {
  echo "[$(date '+%F %T')] $*"
}

# Print the country code taken from the redirect of a title page.
# Netflix does not redirect in the United States.
region_from_redirect() {
  local path="${1#*://*/}" code
  [ -n "$1" ] || { echo us; return; }
  code="${path%%/*}"
  code="${code%%-*}"
  echo "${code,,}"
}

netflix_available() {
  local status redirect region
  status="$(curl --interface "$WG_IF" --user-agent "$USER_AGENT" -sL --max-time 10 \
    -o /dev/null -w '%{http_code}' "https://www.netflix.com/title/81215567")"
  if [ "$status" != 200 ]; then
    log "Netflix check failed: HTTP ${status}"
    return 1
  fi
  [ -n "$REGION" ] || return 0

  if ! redirect="$(curl --interface "$WG_IF" --user-agent "$USER_AGENT" -s --max-time 10 \
    -o /dev/null -w '%{redirect_url}' "https://www.netflix.com/title/80018499")"; then
    log "Netflix region check failed."
    return 1
  fi
  region="$(region_from_redirect "$redirect")"
  if [ "$region" != "${REGION,,}" ]; then
    log "Netflix region is ${region}, wanted ${REGION,,}"
    return 1
  fi
}

reconnect() {
  systemctl restart "wg-quick@${WG_IF}" || log "Could not restart wg-quick@${WG_IF}"
}

notify() {
  log "$1"
  if [ -z "$TELEGRAM_TOKEN" ] || [ -z "$TELEGRAM_CHAT_ID" ]; then
    return 0
  fi
  # The URL holds the bot token: pass it on stdin to keep it out of "ps".
  curl -fsS --max-time 10 -o /dev/null -K - \
    --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" --data-urlencode "text=$1" \
    <<< "url = \"https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage\"" ||
    log "Telegram notification failed."
}

main() {
  local changes=0 delay="$RETRY_MIN"
  while true; do
    if netflix_available; then
      if [ "$changes" -gt 0 ]; then
        notify "WARP on ${NODE_NAME}: Netflix is available again after ${changes} reconnect(s)."
      fi
      changes=0
      delay="$RETRY_MIN"
      sleep "$CHECK_INTERVAL"
      continue
    fi
    changes=$((changes + 1))
    log "Reconnecting WARP (${changes}), next check in ${delay}s"
    reconnect
    sleep "$delay"
    delay=$((delay * 2))
    if [ "$delay" -gt "$RETRY_MAX" ]; then delay="$RETRY_MAX"; fi
  done
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main
fi
