#!/usr/bin/env bash
# Reload only the service serving promo.servgo.ru; checkout is the source of truth.
set -euo pipefail

[[ -n "${SSHPASS:-}" && -n "${SERVER_HOST:-}" && -n "${SERVER_USER:-}" && "${SERVER_PORT:-}" =~ ^[0-9]+$ ]]
niche_sha=$(sha256sum webapp/niches/hall-rental.yaml | cut -d ' ' -f1)
template_sha=$(sha256sum webapp/templates/niche.html | cut -d ' ' -f1)
[[ "$niche_sha" =~ ^[a-f0-9]{64}$ && "$template_sha" =~ ^[a-f0-9]{64}$ ]]

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
sshpass -e ssh -o StrictHostKeyChecking=accept-new \
  -o "UserKnownHostsFile=$tmp/known_hosts" -o ConnectTimeout=8 \
  -p "$SERVER_PORT" "$SERVER_USER@$SERVER_HOST" bash -s -- "$niche_sha" "$template_sha" <<'REMOTE'
set -euo pipefail
unit=servgo-promo-web.service
release=/opt/booking_bot
test "$(systemctl show -p WorkingDirectory --value "$unit")" = "$release"
(
  cd "$release"
  printf '%s  %s\n' "$1" webapp/niches/hall-rental.yaml "$2" webapp/templates/niche.html | sha256sum --check --strict --status
)
systemctl is-active --quiet "$unit"
systemctl restart "$unit"

for attempt in {1..15}; do
  if systemctl is-active --quiet "$unit" && \
     curl -fsS --noproxy '*' --max-time 3 -o /dev/null -H 'Host: promo.servgo.ru' \
        http://127.0.0.1:18080/hall-rental; then
    echo "$unit: local hall-rental returned success"
    exit 0
  fi
  sleep 2
done
echo "::error::Promo service did not become ready after restart."
exit 1
REMOTE

verify() {
  local page="$1" marker
  for marker in 'href="https://servgo.ru/book/6"' 'Посмотреть форму записи в ServGo' \
                'href="#hall-rental-demo"' 'id="hall-rental-demo"' \
                'Это пример, а не внедрение у студии'; do
    grep -Fq -- "$marker" "$page" || return 1
  done
}

for attempt in {1..4}; do
  if curl -fsS --max-time 8 https://promo.servgo.ru/hall-rental -o "$tmp/public" && \
     verify "$tmp/public"; then
    echo "Public hall-rental: both links and the demo disclaimer are live."
    exit 0
  fi
  sleep 2
done
echo "::error::Public hall-rental did not show the booking link, demo anchor and disclaimer."
exit 1
