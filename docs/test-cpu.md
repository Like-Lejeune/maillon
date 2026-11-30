# Test sur une machine sans GPU

But : vérifier qu'un ordinateur ordinaire (pas de carte NVIDIA) sert un modèle
léger à travers Maillon, et mesurer sa vitesse réelle. C'est le chiffre qui
manque pour savoir quelles tâches confier aux machines CPU.

Même déroulé que `test-jalon-21.md` (option A : serveur et agent sur la même
machine), avec les différences ci-dessous.

## Machine

- Windows 10/11 ou Linux, 4 cœurs ou plus, 8 Go de mémoire vive, 20 Go libres.
- llama.cpp version **CPU** (publications GitHub de `ggml-org/llama.cpp`),
  `llama-server` dans le PATH. Pas de pilote NVIDIA nécessaire.

## Modèle proposé : Qwen3 1.7B, Q4_K_M

Dépôt Hugging Face `ggml-org/Qwen3-1.7B-GGUF` (licence Apache 2.0, environ
1,3 Go en Q4_K_M). Copier le nom exact du fichier depuis l'onglet « Files »,
puis calculer empreinte et taille après téléchargement, comme au jalon du 21.

```bash
python -m app.cli add-model qwen3-1.7b \
  --name "Qwen3 1.7B" \
  --url "https://huggingface.co/ggml-org/Qwen3-1.7B-GGUF/resolve/main/<fichier>.gguf" \
  --sha256 <empreinte> --size <taille> \
  --min-vram 2000 --cpu --min-ram 3000 \
  --context 4096 --price-input 50000 --price-output 150000
```

`--cpu` autorise le modèle sur processeur ; `--min-ram 3000` est la mémoire
vive demandée (fichier + contexte + marge).

Qwen3 « réfléchit à voix haute » par défaut, ce qui coûte cher sur processeur :
lancer l'agent avec `MAILLON_LLAMA_ARGS="--reasoning-budget 0"` (à vérifier
avec la version de llama.cpp installée ; sinon ajouter `/no_think` au message).

## Ce qu'il faut voir

| Étape | Attendu |
|---|---|
| `maillon-agent info` | « niveau CPU (estimation) » |
| Inscription | `tier` = `CPU`, `eligible` = vrai |
| Agent lancé | télécharge `qwen3-1.7b` seulement ; un modèle sans `--cpu` n'est jamais téléchargé |
| `engine.log` | options `-ngl 0 -t N` (N = moitié des cœurs) |
| Requête SDK OpenAI | réponse correcte ; un modèle GPU seul répond 503 |
| `MAILLON_HOURS` hors de l'heure actuelle | machine `accepting = false`, requête 503, modèle déchargé |
| `MAILLON_IDLE_ONLY=1` puis usage normal de la machine | pause, puis reprise après 2 min de calme |

## Mesures à noter

Pour 3 requêtes (court, moyen, long) : temps total, tokens générés,
**tokens par seconde**, mémoire vive utilisée pendant la tâche, et ressenti du
propriétaire (la machine reste-t-elle utilisable ?). Refaire avec
`MAILLON_MAX_THREADS` égal au nombre de cœurs pour comparer.

Repère proposé : en dessous de 5 tokens par seconde, réserver ces machines aux travaux
en lot (résumés, classement, extraction) plutôt qu'aux conversations.
