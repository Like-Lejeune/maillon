# Maillon sur le VPS partagé

Installation derrière le Nginx déjà en place, à côté des autres projets. Sur ce
VPS, ne pas utiliser `infra/setup-vps.sh`, `infra/deploy.sh` ni `infra/edge` :
ils sont prévus pour un serveur réservé à Maillon.

| Adresse | Rôle |
|---|---|
| `maillon.psikalab.space` | Site vitrine |
| `appmaillon.psikalab.space` | Interface, API des clients (`/v1`), connexion des machines (`/agent`) |

## Installer ou mettre à jour

```bash
cd /srv/apps && [ -d maillon ] || git clone -b develop https://github.com/Like-Lejeune/maillon
cd /srv/apps/maillon && git fetch origin && git checkout -f -B develop origin/develop
bash vps/deployer.sh
```

Le script crée `vps/.env.production` avec des secrets neufs, démarre les
conteneurs (1,4 Go au plus), branche Nginx, obtient le certificat et programme
une sauvegarde chaque nuit. Il peut être relancé autant de fois que nécessaire.

## Commandes d'administration

```bash
M="docker exec -it maillon-production-server-1 python -m app.cli"
$M create-admin contact@psikalab.space "Yves"
$M add-hf qwen3-1.7b --repo ggml-org/Qwen3-1.7B-GGUF --quant Q4_K_M --name "Qwen3 1.7B" \
   --min-vram 2000 --cpu --min-ram 3000 --context 4096 --price-input 50000 --price-output 150000
$M topup client@exemple.com 25 --note "MoMo réf. 123456"
docker logs --tail 50 maillon-production-server-1
```

## Tester le serveur en ligne

```bash
cd /srv/apps/maillon && python3 vps/tester.py
```

Vérifie les adresses, le HTTPS, la sécurité, les comptes, la facturation, la
sauvegarde (restaurée dans une base d'essai) et, si une machine est en ligne, de
vraies réponses. Les comptes de test sont suspendus à la fin.

## Vérifié automatiquement

`.github/workflows/vps.yml` exécute ce même script sur une machine Ubuntu neuve,
puis fait répondre un vrai modèle sur processeur à travers Nginx.
