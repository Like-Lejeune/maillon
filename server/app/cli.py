"""Commandes d'administration.

Créer un compte admin (impossible par l'API, par conception) :

    docker compose -p maillon-staging exec server python -m app.cli create-admin admin@exemple.com "Nom"

Le mot de passe est demandé au clavier et n'apparaît ni à l'écran ni dans
l'historique du terminal.

Ajouter ou mettre à jour un modèle du catalogue :

    python -m app.cli add-model qwen2.5-7b-instruct \
        --name "Qwen2.5 7B Instruct" \
        --url https://huggingface.co/.../Qwen2.5-7B-Instruct-Q4_K_M.gguf \
        --sha256 <empreinte SHA-256 du fichier> --size <taille en octets> \
        --min-vram 7000 --context 8192 --price-input 100000 --price-output 300000

Un modèle léger, utilisable aussi sur les machines sans GPU :

    python -m app.cli add-model qwen3-1.7b ... --min-vram 2000 --cpu --min-ram 3000

--cpu autorise le modèle sur processeur seul ; --min-ram est la mémoire vive
nécessaire dans ce cas (en Mio), un peu plus que la taille du fichier.

Plus simple pour un modèle de Hugging Face : l'adresse, l'empreinte et la taille
sont lues sur le dépôt, sans télécharger le fichier :

    python -m app.cli add-hf qwen3-1.7b --repo ggml-org/Qwen3-1.7B-GGUF --quant Q4_K_M \
        --name "Qwen3 1.7B" --min-vram 2000 --cpu --min-ram 3000 --context 4096 \
        --price-input 50000 --price-output 150000

Les prix sont en micro-crédits par million de tokens.

Créditer un compte après un paiement reçu (mobile money, virement), en crédits :

    python -m app.cli topup client@exemple.com 25 --note "MoMo réf. 123456"
"""

import argparse
import asyncio
import getpass
import sys

import re

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings
from app.models import Balance, User
from app.security import hash_password


async def _create_admin(email: str, name: str, password: str) -> int:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            existing = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
            if existing is not None:
                print(f"Un compte existe déjà avec l'adresse {email}.", file=sys.stderr)
                return 1
            user = User(email=email, name=name, role="admin", password_hash=hash_password(password))
            db.add(user)
            await db.flush()
            db.add(Balance(user_id=user.id))
            await db.commit()
            print(f"Compte admin créé : {email}")
            return 0
    finally:
        await engine.dispose()


async def _add_model(args: argparse.Namespace) -> int:
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,119}", args.slug):
        print("Identifiant invalide : minuscules, chiffres, « . », « - » et « _ ».", file=sys.stderr)
        return 1
    if not re.fullmatch(r"[0-9a-f]{64}", args.sha256.lower()):
        print("Empreinte SHA-256 invalide (64 caractères hexadécimaux).", file=sys.stderr)
        return 1
    if args.cpu and args.min_ram <= 0:
        print("--cpu demande aussi --min-ram (mémoire vive nécessaire, en Mio).", file=sys.stderr)
        return 1
    if not args.url.startswith("https://"):
        print("L'adresse du fichier doit être en HTTPS.", file=sys.stderr)
        return 1
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(
                text(
                    """
                    INSERT INTO models (slug, display_name, min_vram_mb, cpu_ok, min_ram_mb,
                                        context_length, file_url, file_sha256, file_size_bytes,
                                        price_input_per_mtok, price_output_per_mtok, is_active)
                    VALUES (:slug, :name, :vram, :cpu, :ram, :ctx, :url, :sha, :size, :pin, :pout, true)
                    ON CONFLICT (slug) DO UPDATE SET
                        display_name = EXCLUDED.display_name, min_vram_mb = EXCLUDED.min_vram_mb,
                        cpu_ok = EXCLUDED.cpu_ok, min_ram_mb = EXCLUDED.min_ram_mb,
                        context_length = EXCLUDED.context_length, file_url = EXCLUDED.file_url,
                        file_sha256 = EXCLUDED.file_sha256, file_size_bytes = EXCLUDED.file_size_bytes,
                        price_input_per_mtok = EXCLUDED.price_input_per_mtok,
                        price_output_per_mtok = EXCLUDED.price_output_per_mtok, is_active = true
                    RETURNING (xmax = 0) AS created
                    """
                ),
                {
                    "slug": args.slug, "name": args.name, "vram": args.min_vram, "ctx": args.context,
                    "cpu": args.cpu, "ram": args.min_ram,
                    "url": args.url, "sha": args.sha256.lower(), "size": args.size,
                    "pin": args.price_input, "pout": args.price_output,
                },
            )
            created = result.scalar_one()
        print(f"Modèle {args.slug} {'ajouté' if created else 'mis à jour'}.")
        return 0
    finally:
        await engine.dispose()


def pick_hf_file(entries: list[dict], quant: str) -> dict:
    """Le fichier GGUF du dépôt qui porte cette quantification, avec son empreinte."""
    files = [
        e for e in entries
        if e.get("path", "").lower().endswith(".gguf")
        and quant.lower() in e["path"].lower()
        and "mmproj" not in e["path"].lower()
    ]
    if len(files) != 1:
        names = ", ".join(e["path"] for e in files or entries if e.get("path", "").lower().endswith(".gguf"))
        raise ValueError(f"{len(files)} fichier(s) pour « {quant} ». Fichiers du dépôt : {names or 'aucun GGUF'}")
    if not (files[0].get("lfs") or {}).get("oid"):
        raise ValueError(f"Empreinte absente pour {files[0]['path']}.")
    return files[0]


def _resolve_hf(args: argparse.Namespace) -> bool:
    import json
    import urllib.request

    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", args.repo):
        print("Dépôt invalide (attendu : auteur/nom).", file=sys.stderr)
        return False
    base = "https://huggingface.co"
    try:
        with urllib.request.urlopen(f"{base}/api/models/{args.repo}", timeout=30) as response:
            revision = json.load(response)["sha"]
        with urllib.request.urlopen(f"{base}/api/models/{args.repo}/tree/{revision}", timeout=30) as response:
            entry = pick_hf_file(json.load(response), args.quant)
    except (OSError, ValueError, KeyError) as error:
        print(f"Hugging Face : {error}", file=sys.stderr)
        return False
    # Adresse figée sur cette version du dépôt : le fichier ne peut pas changer sous l'empreinte.
    args.url = f"{base}/{args.repo}/resolve/{revision}/{entry['path']}"
    args.sha256, args.size = entry["lfs"]["oid"], entry["lfs"].get("size") or entry["size"]
    print(f"Fichier : {entry['path']} ({args.size / 1e9:.2f} Go), empreinte {args.sha256[:12]}…")
    return True


async def _topup(args: argparse.Namespace) -> int:
    from decimal import Decimal, InvalidOperation

    from app import billing

    try:
        micro = int(Decimal(args.credits) * 1_000_000)
    except InvalidOperation:
        print("Montant invalide.", file=sys.stderr)
        return 1
    if micro <= 0:
        print("Le montant doit être positif.", file=sys.stderr)
        return 1
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as connection:
            user_id = (
                await connection.execute(
                    text("SELECT id FROM users WHERE email = :e"), {"e": args.email.strip().lower()}
                )
            ).scalar_one_or_none()
            if user_id is None:
                print(f"Aucun compte pour {args.email}.", file=sys.stderr)
                return 1
            after = await billing.topup(connection, user_id, micro, args.note)
            await connection.commit()
        print(f"{args.credits} crédit(s) ajouté(s). Solde : {after / 1_000_000:g} crédit(s).")
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-admin", help="Créer un compte admin")
    create.add_argument("email")
    create.add_argument("name")
    direct = commands.add_parser("add-model", help="Ajouter ou mettre à jour un modèle du catalogue")
    direct.add_argument("slug")
    direct.add_argument("--url", required=True, help="Adresse HTTPS du fichier GGUF")
    direct.add_argument("--sha256", required=True)
    direct.add_argument("--size", type=int, required=True, help="Taille du fichier en octets")
    hub = commands.add_parser("add-hf", help="Ajouter un modèle GGUF publié sur Hugging Face")
    hub.add_argument("slug")
    hub.add_argument("--repo", required=True, help="Dépôt, ex. ggml-org/Qwen3-1.7B-GGUF")
    hub.add_argument("--quant", default="Q4_K_M", help="Quantification du fichier, ex. Q4_K_M")
    for model in (direct, hub):
        model.add_argument("--name", required=True)
        model.add_argument("--min-vram", type=int, required=True, help="Mémoire GPU minimale, en Mio")
        model.add_argument("--cpu", action="store_true", help="Le modèle tourne aussi sur processeur seul")
        model.add_argument("--min-ram", type=int, default=0, help="Mémoire vive nécessaire sur processeur, en Mio")
        model.add_argument("--context", type=int, default=8192)
        model.add_argument("--price-input", type=int, required=True)
        model.add_argument("--price-output", type=int, required=True)
    top = commands.add_parser("topup", help="Créditer un compte (paiement reçu hors plateforme)")
    top.add_argument("email")
    top.add_argument("credits", help="Montant en crédits, ex. 25 ou 2.5")
    top.add_argument("--note", default=None, help="Référence du paiement")
    args = parser.parse_args()

    if args.command == "topup":
        return asyncio.run(_topup(args))
    if args.command == "add-hf" and not _resolve_hf(args):
        return 1
    if args.command in ("add-model", "add-hf"):
        return asyncio.run(_add_model(args))

    password = getpass.getpass("Mot de passe (10 caractères minimum) : ")
    if len(password) < 10:
        print("Mot de passe trop court.", file=sys.stderr)
        return 1
    if password != getpass.getpass("Confirmation : "):
        print("Les deux saisies diffèrent.", file=sys.stderr)
        return 1
    return asyncio.run(_create_admin(args.email.strip().lower(), args.name.strip(), password))


if __name__ == "__main__":
    sys.exit(main())
