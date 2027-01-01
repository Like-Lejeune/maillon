#!/usr/bin/env bash
# Installe ou met à jour Maillon sur le VPS partagé (derrière Nginx). Peut être relancé sans risque.
#   cd /srv/apps/maillon && bash vps/deployer.sh
# Lancer avec le compte yves, pas en root. Remplace infra/setup-vps.sh, infra/deploy.sh et infra/edge.
# SANS_HTTPS=1 : s'arrête avant le certificat (tests automatiques).
set -euo pipefail
cd "$(dirname "$0")/.."
RACINE=$PWD
export ENV_FILE="$RACINE/vps/.env.production"
export STACK_NAME=maillon-production
export MODELS_PATH=/srv/apps/maillon-modeles
DC=(docker compose -p maillon-production --env-file "$ENV_FILE" -f infra/docker-compose.yml -f vps/docker-compose.vps.yml)

etape() { printf '\n== %s\n' "$*"; }
stop()  { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }
val()   { grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- || true; }

[ "$(id -u)" -ne 0 ] || stop "lancez ce script avec votre compte, pas en root."
docker info >/dev/null 2>&1 || stop "Docker inaccessible : sudo usermod -aG docker $USER, puis reconnectez-vous."
for outil in nginx openssl curl; do sudo sh -c "command -v $outil" >/dev/null || stop "$outil n'est pas installé."; done

etape "Configuration"
if [ ! -f "$ENV_FILE" ]; then
  (umask 077; cp vps/env.production.example "$ENV_FILE")
  for v in DB_PASSWORD REDIS_PASSWORD APP_SECRET AGENT_TOKEN_SECRET; do
    sed -i "s|^$v=.*|$v=$(openssl rand -hex 32)|" "$ENV_FILE"
  done
  echo "vps/.env.production créé, secrets générés."
fi
chmod 600 "$ENV_FILE"
sed -i 's/\r$//' "$ENV_FILE"
for v in SITE_DOMAIN APP_DOMAIN CERTBOT_EMAIL DB_NAME DB_USER DB_PASSWORD REDIS_PASSWORD APP_SECRET AGENT_TOKEN_SECRET; do
  [ -n "$(val $v)" ] || stop "$v est vide dans vps/.env.production"
done
SITE=$(val SITE_DOMAIN); APP=$(val APP_DOMAIN)
mkdir -p "$MODELS_PATH"
docker network inspect maillon_edge >/dev/null 2>&1 || docker network create maillon_edge >/dev/null

if [ -n "$("${DC[@]}" ps -q --status running postgres)" ]; then
  etape "Sauvegarde avant mise à jour"
  bash vps/sauvegarde.sh
fi

etape "Serveur et base"
"${DC[@]}" build server
"${DC[@]}" up -d --wait postgres redis
"${DC[@]}" run --rm --no-deps server alembic upgrade head
"${DC[@]}" up -d
pret=non
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8020/health >/dev/null 2>&1; then pret=oui; break; fi
  sleep 2
done
[ "$pret" = oui ] || { "${DC[@]}" logs --tail 40 server; stop "le serveur ne répond pas (journal ci-dessus)."; }
echo "Le serveur répond."

etape "Interface web et site"
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$RACINE/web:/app" -w /app node:22-alpine \
  sh -c "npm ci --no-audit --no-fund && npm run build"
[ -f web/dist/index.html ] || stop "la compilation de l'interface n'a rien produit."
publier() {   # publier <source> <destination>
  sudo rm -rf "$2.nouveau"
  sudo mkdir -p "$2.nouveau"
  sudo cp -R "$1/." "$2.nouveau/"
  sudo chown -R root:root "$2.nouveau"
  sudo chmod -R u=rwX,go=rX "$2.nouveau"
  sudo rm -rf "$2"
  sudo mv "$2.nouveau" "$2"
}
publier web/dist /var/www/maillon-web
publier site /var/www/maillon-site

etape "Nginx"
CONF=/etc/nginx/sites-available/maillon
if [ ! -f "$CONF" ]; then
  sed "s/__SITE_DOMAIN__/$SITE/; s/__APP_DOMAIN__/$APP/" vps/nginx-maillon.conf | sudo tee "$CONF" >/dev/null
  sudo ln -sf "$CONF" /etc/nginx/sites-enabled/maillon
  if ! sudo nginx -t; then
    sudo rm -f /etc/nginx/sites-enabled/maillon "$CONF"
    stop "configuration Nginx refusée et retirée ; les autres sites ne changent pas."
  fi
  sudo systemctl reload nginx
else
  echo "Déjà en place (non modifié) : $CONF"
fi

etape "Sauvegarde chaque nuit à 2 h 15"
if grep -qF "$RACINE/vps/sauvegarde.sh" <<<"$(crontab -l 2>/dev/null || true)"; then
  echo "Déjà programmée."
else
  mkdir -p vps/sauvegardes; chmod 700 vps/sauvegardes
  { crontab -l 2>/dev/null || true; echo "15 2 * * * bash $RACINE/vps/sauvegarde.sh >> $RACINE/vps/sauvegardes/journal.log 2>&1"; } | crontab -
  echo "Programmée."
fi

if [ "${SANS_HTTPS:-}" = 1 ]; then printf '\nInstallé, sans HTTPS.\n'; exit 0; fi

etape "HTTPS"
IP=$(curl -fsS -4 --max-time 10 https://api.ipify.org || true)
for d in "$SITE" "$APP"; do
  r=$(getent ahostsv4 "$d" | awk 'NR==1{print $1}' || true)
  if [ -z "$IP" ] || [ "$r" != "$IP" ]; then
    stop "$d pointe vers « ${r:-rien} », ce serveur est « ${IP:-inconnu} ». Corrigez l'enregistrement DNS A, puis relancez. Le reste est installé."
  fi
done
sudo certbot --nginx -d "$SITE" -d "$APP" --redirect --non-interactive --agree-tos --keep-until-expiring --expand -m "$(val CERTBOT_EMAIL)"
curl -fsS --max-time 15 "https://$APP/health" >/dev/null || stop "https://$APP/health ne répond pas."

printf '\nMaillon est en ligne : https://%s · https://%s\n' "$SITE" "$APP"
