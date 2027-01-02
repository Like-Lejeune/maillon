#!/usr/bin/env python3
"""Vérifie Maillon en ligne, de l'extérieur et de l'intérieur. À lancer sur le VPS :

    cd /srv/apps/maillon && python3 vps/tester.py

Crée deux comptes de test, les crédite de 1 crédit, puis retire leurs clés et leur
machine et suspend les comptes. Ne touche à aucun autre compte, n'affiche aucun secret.
Si une machine est en ligne, pose aussi de vraies questions au modèle.
Options : --http (sans HTTPS, pour les tests automatiques).
"""
import argparse
import json
import secrets
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ICI = Path(__file__).resolve().parent
SERVEUR, BASE = "maillon-production-server-1", "maillon-production-postgres-1"
parser = argparse.ArgumentParser(description="Vérifie Maillon en ligne")
parser.add_argument("--http", action="store_true")
HTTP = parser.parse_args().http
reglages = dict(
    ligne.split("=", 1) for ligne in (ICI / ".env.production").read_text().splitlines()
    if "=" in ligne and not ligne.startswith("#")
)
SITE, APP = reglages["SITE_DOMAIN"].strip(), reglages["APP_DOMAIN"].strip()
S = "http" if HTTP else "https"
bilan = {"ok": 0, "ko": [], "info": []}


def titre(texte):
    print(f"\n== {texte}")


def verifie(nom, condition, detail=""):
    if condition:
        bilan["ok"] += 1
        print(f"  ok  {nom}")
    else:
        bilan["ko"].append(f"{nom} {detail}".strip())
        print(f"  KO  {nom} {detail}")
    return bool(condition)


def info(texte):
    bilan["info"].append(texte)
    print(f"  --  {texte}")


class SansRedirection(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


ouvre = urllib.request.build_opener(SansRedirection, urllib.request.ProxyHandler({})).open


def appel(methode, url, corps=None, jeton=None, brut=None):
    """(statut, en-têtes, corps JSON ou texte)."""
    if url.startswith("/"):
        url = f"{S}://{APP}{url}"
    requete = urllib.request.Request(url, method=methode)
    requete.add_header("Accept-Language", "fr")
    donnees = brut if brut is not None else (json.dumps(corps).encode() if corps is not None else None)
    if donnees is not None:
        requete.add_header("Content-Type", "application/json")
    if jeton:
        requete.add_header("Authorization", f"Bearer {jeton}")
    try:
        reponse = ouvre(requete, donnees, timeout=150)
    except urllib.error.HTTPError as erreur:
        reponse = erreur
    except OSError as erreur:
        return 0, {}, str(erreur)
    texte = reponse.read().decode(errors="replace")
    try:
        contenu = json.loads(texte)
    except ValueError:
        contenu = texte
    return reponse.status, reponse.headers, contenu


def code(contenu):
    return (contenu.get("error") or {}).get("code") if isinstance(contenu, dict) else None


def commande(*args, entree=None):
    fin = subprocess.run(args, capture_output=True, text=True, input=entree, check=False)
    return fin.returncode, (fin.stdout + fin.stderr if fin.returncode else fin.stdout).strip()


def sql(requete, base=None):
    cible = base or '"$POSTGRES_DB"'
    return commande("docker", "exec", "-i", BASE, "sh", "-c", f'psql -U "$POSTGRES_USER" -d {cible} -At', entree=requete)[1]


def ouvert(hote, port):
    try:
        with socket.create_connection((hote, port), timeout=3):
            return True
    except OSError:
        return False


def adresses():
    titre("Adresses et HTTPS")
    statut, entetes, page = appel("GET", f"{S}://{SITE}/")
    verifie(f"Le site répond ({SITE})", statut == 200 and "Maillon" in str(page), f"statut {statut} {str(page)[:80]}")
    verifie("Le site donne la vraie adresse de l'API", f"{APP}/v1" in str(page))
    statut, entetes, sante = appel("GET", "/health")
    verifie("Le serveur, la base et Redis vont bien", statut == 200 and sante.get("status") == "ok", str(sante)[:120])
    verifie("Mode production", isinstance(sante, dict) and sante.get("env") == "production")
    statut, entetes, page = appel("GET", "/inscription")
    verifie("L'interface s'ouvre", statut == 200 and "<title>Maillon" in str(page), f"statut {statut}")
    verifie("En-têtes de protection", entetes.get("X-Content-Type-Options") == "nosniff" and entetes.get("X-Frame-Options") == "DENY")
    if not HTTP:
        for domaine in (SITE, APP):
            statut, entetes, _ = appel("GET", f"http://{domaine}/")
            verifie(f"http renvoie vers https ({domaine})", statut in (301, 308) and entetes.get("Location", "").startswith("https://"), f"statut {statut}")
            try:
                with socket.create_connection((domaine, 443), timeout=10) as brut:
                    with ssl.create_default_context().wrap_socket(brut, server_hostname=domaine) as tls:
                        jours = int((ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"]) - time.time()) / 86400)
                verifie(f"Certificat valide encore {jours} jours ({domaine})", jours > 14)
            except OSError as erreur:
                verifie(f"Certificat ({domaine})", False, str(erreur))
        for port, quoi in ((8020, "serveur"), (5432, "base"), (6379, "Redis")):
            verifie(f"Port {port} ({quoi}) fermé depuis l'extérieur", not ouvert(socket.gethostbyname(APP), port))


def securite(client, fournisseur, cle):
    titre("Sécurité")
    for chemin in ("/.env", "/.git/config", "/docs", "/openapi.json", "/api/docs"):
        _, _, page = appel("GET", chemin)
        fuite = any(m in str(page) for m in ("DB_PASSWORD", "[core]", "swagger", '"openapi"'))
        verifie(f"{chemin} ne révèle rien", not fuite)
    verifie("Sans clé : refusé", appel("GET", "/v1/models")[0] == 401)
    verifie("Fausse clé : refusée", appel("GET", "/v1/models", jeton="mk_live_faux")[0] == 401)
    verifie("Une session ne sert pas de clé", appel("GET", "/v1/models", jeton=client)[0] == 401)
    verifie("Une clé ne sert pas de session", appel("GET", "/api/me", jeton=cle)[0] == 401)
    verifie("Un client ne voit pas les machines", appel("GET", "/api/machines", jeton=client)[0] == 403)
    verifie("Un fournisseur ne crée pas de clé", appel("POST", "/api/api-keys", {"name": "x"}, fournisseur)[0] == 403)
    admin = {"email": "x@example.com", "password": secrets.token_hex(8), "name": "x", "role": "admin"}
    verifie("Impossible de s'inscrire comme administrateur", appel("POST", "/api/auth/register", admin)[0] == 422)
    message = b'{"model":"x","messages":[{"role":"user","content":"a\\u0000b"}]}'
    verifie("Caractère nul refusé proprement", appel("POST", "/v1/chat/completions", jeton=cle, brut=message)[0] == 422)
    verifie("JSON invalide refusé proprement", appel("POST", "/v1/chat/completions", jeton=cle, brut=b"{")[0] == 422)
    verifie("Date absurde refusée proprement", appel("GET", "/api/usage?from=9999-12-31&to=9999-12-31", jeton=client)[0] == 400)


def machine_fictive(fournisseur):
    titre("Inscription d'une machine")
    statut, _, creee = appel("POST", "/api/machines", {"name": "Test automatique"}, fournisseur)
    if not verifie("Machine déclarée", statut == 201, str(creee)[:150]):
        return
    materiel = {"os": "Test", "gpu_model": None, "vram_mb": 0, "cpu_cores": 4, "ram_mb": 8000, "disk_free_gb": 60}
    corps = {"enrollment_token": creee["enrollment_token"], "agent_version": "0.5.1", "hardware": materiel}
    statut, _, agent = appel("POST", "/agent/enroll", corps)
    verifie("PC sans carte graphique accepté", statut == 201 and agent.get("tier") == "CPU", str(agent)[:150])
    if statut == 201:
        attendu = f"{'ws' if HTTP else 'wss'}://{APP}/agent/ws"
        verifie("Adresse du canal temps réel correcte", agent["websocket_url"] == attendu, agent["websocket_url"])
    verifie("Jeton d'inscription à usage unique", appel("POST", "/agent/enroll", corps)[0] == 401)
    appel("DELETE", f"/api/machines/{creee['machine']['id']}", jeton=fournisseur)
    if statut == 201:
        verifie("Machine retirée : son jeton ne marche plus", appel("GET", "/agent/me", jeton=agent["agent_token"])[0] == 401)


def pose(modele, question, cle, jetons=120):
    return appel("POST", "/v1/chat/completions",
                 {"model": modele, "messages": [{"role": "user", "content": question}], "max_tokens": jetons, "temperature": 0}, cle)


def inference(email, client, cle):
    titre("Requêtes à l'IA et facturation")
    _, _, liste = appel("GET", "/v1/models", jeton=cle)
    modeles = [m["id"] for m in liste.get("data", [])] if isinstance(liste, dict) else []
    verifie("Modèle inconnu refusé", code(pose("inconnu", "x", cle)[2]) == "model_not_found")
    if not modeles:
        info("Aucun modèle au catalogue : ajoutez-en un avec add-hf (voir vps/README.md), puis relancez ce test.")
        return
    info(f"Modèles au catalogue : {', '.join(modeles)}")
    modele = modeles[0]
    verifie("Sans crédit : refusé (402)", pose(modele, "Bonjour", cle)[0] == 402)
    retour, texte = commande("docker", "exec", SERVEUR, "python", "-m", "app.cli", "topup", email, "1", "--note", "test automatique")
    verifie("Recharge de 1 crédit", retour == 0, texte[-150:])
    verifie("Texte beaucoup trop long refusé avant d'occuper une machine",
            code(appel("POST", "/v1/chat/completions", {"model": modele, "messages": [{"role": "user", "content": "x" * 190_000}] * 20}, cle)[2])
            == "context_length_exceeded")
    en_ligne = sql(
        "SELECT count(DISTINCT m.id) FROM machines m JOIN machine_models mm ON mm.machine_id = m.id "
        f"JOIN models md ON md.id = mm.model_id AND md.slug = '{modele}' WHERE m.status = 'online' AND m.accepting AND m.removed_at IS NULL")
    if en_ligne == "0":
        debut = time.monotonic()
        statut, _, corps = pose(modele, "Bonjour", cle)
        verifie("Sans machine : erreur claire (503) après l'attente prévue", statut == 503 and time.monotonic() - debut < 40, f"statut {statut}")
        solde = appel("GET", "/api/balance", jeton=client)[2]
        verifie("… et rien n'est facturé", solde.get("available") == 1_000_000 and solde.get("reserved") == 0, str(solde))
        info("Aucune machine en ligne avec ce modèle : les vraies réponses ne sont pas testées.")
        return
    info(f"{en_ligne} machine(s) en ligne")

    debut = time.monotonic()
    statut, _, corps = pose(modele, "Extrais le montant en JSON : Mme Ngo demande un prêt de 750 000 FCFA.", cle)
    if verifie("Réponse complète", statut == 200 and corps["choices"][0]["message"]["content"].strip(), str(corps)[:200]):
        print(f"        {time.monotonic() - debut:.1f} s : {corps['choices'][0]['message']['content'].strip()[:160]!r}")
        prix = next(m["pricing"] for m in liste["data"] if m["id"] == modele)
        cout = -(-(corps["usage"]["prompt_tokens"] * prix["input"] + corps["usage"]["completion_tokens"] * prix["output"]) // 1_000_000)
        solde = appel("GET", "/api/balance", jeton=client)[2]
        verifie(f"Débit exact : {cout} micro-crédits", solde["available"] == 1_000_000 - cout, str(solde))

    requete = urllib.request.Request(f"{S}://{APP}/v1/chat/completions", method="POST", data=json.dumps({
        "model": modele, "stream": True, "max_tokens": 120,
        "messages": [{"role": "user", "content": "Explique en trois phrases à quoi sert une facture."}]}).encode())
    requete.add_header("Content-Type", "application/json")
    requete.add_header("Authorization", f"Bearer {cle}")
    instants, texte, fini = [], "", False
    debut = time.monotonic()
    try:
        for ligne in ouvre(requete, timeout=150):
            ligne = ligne.decode().strip()
            if ligne == "data: [DONE]":
                fini = True
            elif ligne.startswith("data: "):
                choix = json.loads(ligne[6:]).get("choices") or [{}]
                morceau = (choix[0].get("delta") or {}).get("content")
                if morceau:
                    instants.append(time.monotonic() - debut)
                    texte += morceau
    except (OSError, ValueError) as erreur:
        info(f"Flux interrompu : {erreur}")
    verifie("Réponse en flux, jusqu'au bout", fini and texte.strip())
    if instants:
        verifie("Les mots arrivent au fur et à mesure (Nginx ne les retient pas)", instants[-1] - instants[0] > 0.3 and len(instants) > 3)
        print(f"        premier mot {instants[0]:.1f} s, fin {instants[-1]:.1f} s")

    with ThreadPoolExecutor(4) as groupe:
        statuts = list(groupe.map(lambda i: pose(modele, f"Écris le nombre {i}.", cle, 10)[0], range(4)))
    verifie("4 requêtes en même temps", 200 in statuts and set(statuts) <= {200, 503}, str(statuts))


def comptabilite():
    titre("Comptabilité")
    verifie("Aucun crédit bloqué sans requête en cours", sql(
        "SELECT count(*) FROM balances b WHERE reserved <> coalesce((SELECT sum(j.reserved) FROM jobs j WHERE j.client_id = b.user_id), 0)") == "0")
    verifie("Aucune requête oubliée", sql(
        "SELECT count(*) FROM jobs WHERE status IN ('queued','assigned','running') AND created_at < now() - interval '15 minutes'") == "0")
    verifie("Registre équilibré (client = fournisseur + plateforme)", sql(
        "SELECT count(*) FROM (SELECT 1 FROM ledger_entries WHERE job_id IS NOT NULL GROUP BY job_id HAVING sum(amount) <> 0) x") == "0")
    verifie("Soldes égaux au registre", sql(
        "SELECT count(*) FROM (SELECT 1 FROM balances b LEFT JOIN ledger_entries l ON l.user_id = b.user_id "
        "GROUP BY b.user_id HAVING b.available + b.pending <> coalesce(sum(l.amount), 0)) x") == "0")


def sauvegarde():
    titre("Sauvegarde")
    retour, texte = commande("bash", str(ICI / "sauvegarde.sh"))
    if not verifie("Sauvegarde créée", retour == 0, texte[-200:]):
        return
    fichier = max((ICI / "sauvegardes").glob("base-*.dump"), key=lambda f: f.stat().st_mtime)
    sql("DROP DATABASE IF EXISTS maillon_verif", "postgres")
    sql("CREATE DATABASE maillon_verif", "postgres")
    try:
        with fichier.open("rb") as flux:
            fin = subprocess.run(["docker", "exec", "-i", BASE, "sh", "-c", 'pg_restore -U "$POSTGRES_USER" -d maillon_verif --exit-on-error'],
                                 stdin=flux, capture_output=True, check=False)
        compte = "SELECT (SELECT count(*) FROM users) || '/' || (SELECT count(*) FROM ledger_entries)"
        verifie("Sauvegarde restaurée à l'identique dans une base d'essai",
                fin.returncode == 0 and sql(compte, "maillon_verif") == sql(compte), fin.stderr.decode()[-200:])
    finally:
        sql("DROP DATABASE IF EXISTS maillon_verif", "postgres")
    programmee = commande("crontab", "-l")[1]
    verifie("Sauvegarde programmée chaque nuit", "maillon/vps/sauvegarde.sh" in programmee)


def serveur():
    titre("Santé du serveur")
    for conteneur in (SERVEUR, BASE, "maillon-production-redis-1"):
        etat = commande("docker", "inspect", "-f", "{{.State.Running}} {{.RestartCount}} {{.State.OOMKilled}}", conteneur)[1]
        verifie(f"{conteneur} stable", etat == "true 0 false", f"(en marche, redémarrages, mémoire saturée : {etat})")
    for ligne in commande("docker", "stats", "--no-stream", "--format", "{{.Name}} : {{.MemUsage}}")[1].splitlines():
        if "maillon" in ligne:
            print(f"        {ligne}")
    libre = commande("df", "--output=avail", "-BG", "/")[1].split()[-1].rstrip("G")
    verifie(f"Disque : {libre} Go libres", int(libre) >= 10)
    _, journal = commande("sh", "-c", f"docker logs --since 24h {SERVEUR} 2>&1 | grep -c 'Erreur non gérée'")
    verifie("Aucune erreur interne depuis 24 h", journal.strip().startswith("0"), f"({journal.strip()} : docker logs {SERVEUR})")


def main():
    print(f"Test de Maillon : {S}://{SITE} et {S}://{APP}")
    adresses()
    titre("Comptes")
    marque, secret = secrets.token_hex(4), secrets.token_urlsafe(16)
    emails = {role: f"test-{role}-{marque}@example.com" for role in ("client", "provider")}
    sessions = {}
    cles = []
    try:
        for role, email in emails.items():
            statut, _, corps = appel("POST", "/api/auth/register", {"email": email, "password": secret, "name": "Test automatique", "role": role})
            if not verifie(f"Inscription {role}", statut == 201, str(corps)[:150]):
                return
            sessions[role] = corps["token"]
        double = {"email": emails["client"].upper(), "password": secret, "name": "x", "role": "client"}
        verifie("Deux comptes pour la même adresse : refusé", appel("POST", "/api/auth/register", double)[0] == 409)
        verifie("Mauvais mot de passe refusé", appel("POST", "/api/auth/login", {"email": emails["client"], "password": "non"})[0] == 401)
        statut, _, corps = appel("POST", "/api/auth/login", {"email": emails["client"], "password": secret})
        verifie("Connexion", statut == 200)
        if statut == 200:
            appel("POST", "/api/auth/logout", jeton=corps["token"])
            verifie("Après déconnexion, la session ne marche plus", appel("GET", "/api/me", jeton=corps["token"])[0] == 401)
        for _ in range(2):
            corps = appel("POST", "/api/api-keys", {"name": "Test"}, sessions["client"])[2]
            cles.append(corps)
        verifie("Clés API créées", all("key" in c for c in cles))
        appel("DELETE", f"/api/api-keys/{cles[1]['id']}", jeton=sessions["client"])
        verifie("Clé révoquée : refusée aussitôt", appel("GET", "/v1/models", jeton=cles[1]["key"])[0] == 401)
        securite(sessions["client"], sessions["provider"], cles[0]["key"])
        machine_fictive(sessions["provider"])
        inference(emails["client"], sessions["client"], cles[0]["key"])
        comptabilite()
        sauvegarde()
        serveur()
        titre("Limites")
        freine = False
        for _ in range(125):  # la minute peut changer en cours de route
            if appel("GET", "/v1/models", jeton=cles[0]["key"])[0] != 200:
                break
            if pose("inconnu", "x", cles[0]["key"])[0] == 429:
                freine = True
                break
        verifie("Plus de 60 requêtes par minute sur une clé : freinées", freine)
        with ThreadPoolExecutor(10) as groupe:
            statuts = list(groupe.map(lambda _: appel("POST", "/api/auth/login", {"email": f"test-{marque}@example.com", "password": "non"})[0], range(30)))
        verifie("Essais de mots de passe en masse : freinés", statuts.count(429) >= 5, str(statuts))
    finally:
        if cles and "client" in sessions:
            appel("DELETE", f"/api/api-keys/{cles[0].get('id')}", jeton=sessions["client"])
        sql(f"UPDATE users SET status = 'suspended' WHERE email IN ('{emails['client']}', '{emails['provider']}')")
        print("\nComptes de test suspendus.")


main()
print(f"\n{'=' * 60}\n{bilan['ok']} vérifications réussies, {len(bilan['ko'])} en échec")
for echec in bilan["ko"]:
    print(f"  KO  {echec}")
for note in bilan["info"]:
    print(f"  --  {note}")
sys.exit(1 if bilan["ko"] else 0)
