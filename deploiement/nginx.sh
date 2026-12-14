#!/bin/sh
# Installe le site dans nginx et obtient le certificat. À lancer avec sudo depuis le dossier du projet :
#   sudo sh deploiement/nginx.sh
set -e
SITE=qcm-eleves.soleiljaune.be
ICI=$(dirname "$0")
cp "$ICI/proxy.inc" /etc/nginx/qcm-proxy.inc
if [ ! -f "/etc/letsencrypt/live/$SITE/fullchain.pem" ]; then
  # 1re fois : site en HTTP seul le temps que certbot vérifie le domaine.
  sed '/listen 443/,$d' "$ICI/nginx.conf" | sed '$d' > "/etc/nginx/sites-enabled/$SITE"
  nginx -t && systemctl reload nginx
  certbot certonly --webroot -w /var/www/letsencrypt -d "$SITE"
fi
cp "$ICI/nginx.conf" "/etc/nginx/sites-enabled/$SITE"
nginx -t && systemctl reload nginx
echo "OK : https://$SITE"
