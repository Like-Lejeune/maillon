# Agent Maillon

Programme installé sur chaque machine de calcul. Version 0.4 : il mesure le
matériel, inscrit la machine, la garde connectée au réseau, télécharge les
modèles demandés et exécute les tâches avec llama.cpp, sur GPU ou sur
processeur. Le propriétaire choisit quand sa machine travaille.

Une machine puissante est la bienvenue, mais pas obligatoire : un ordinateur
de bureau ou un portable ordinaire sert les modèles légers.

## Prérequis

- Linux ou Windows 10/11, 64 bits.
- Python 3.10 ou plus récent.
- Avec une carte NVIDIA : son pilote (il fournit `nvidia-smi`).
- Sans carte NVIDIA : rien de plus. La machine travaille sur processeur
  (niveau CPU, modèles légers).

## Moteur d'inférence (llama.cpp)

L'agent fait tourner les modèles avec `llama-server`, de l'une de ces deux façons :

| Méthode | Installation | Réglage |
|---|---|---|
| Exécutable | Télécharger llama.cpp depuis ses publications GitHub (version **CUDA** avec une carte NVIDIA, version **CPU** sinon) et rendre `llama-server` accessible dans le PATH | `MAILLON_LLAMA_SERVER` pour indiquer un autre chemin |
| Docker | Docker ; avec GPU, aussi le NVIDIA Container Toolkit (Linux) ou Docker Desktop avec WSL2 (Windows) | `MAILLON_LLAMA_IMAGE` (GPU, par défaut `ghcr.io/ggml-org/llama.cpp:server-cuda`) et `MAILLON_LLAMA_IMAGE_CPU` (par défaut `ghcr.io/ggml-org/llama.cpp:server`) |

Par défaut (`MAILLON_ENGINE=auto`), l'exécutable est préféré s'il est trouvé,
sinon Docker. `MAILLON_ENGINE=binary` ou `docker` force un choix.

### GPU ou processeur

| Réglage | Effet |
|---|---|
| `MAILLON_DEVICE=auto` (défaut) | GPU si le modèle tient dans sa mémoire avec 1 Go de marge, sinon processeur |
| `MAILLON_DEVICE=cpu` ou `gpu` | Force l'un ou l'autre |
| `MAILLON_MAX_THREADS=3` | Cœurs donnés au moteur sur processeur (par défaut la moitié) : le reste reste au propriétaire |

`llama-server` n'écoute que sur la machine elle-même (127.0.0.1) : rien n'est
ouvert sur le réseau. Ses journaux vont dans `engine.log`, à côté de la configuration.

## Installation

Copiez le dossier `agent/` du dépôt sur la machine, puis :

| Système | Commande, depuis le dossier `agent/` |
|---|---|
| Linux | `bash install.sh` |
| Windows | `powershell -ExecutionPolicy Bypass -File .\install.ps1` |

Aucun droit administrateur n'est nécessaire.

## Inscrire la machine

1. Dans l'espace fournisseur, déclarez la machine : un **jeton d'inscription**
   s'affiche. Il ne sert qu'une fois et expire après 24 heures.
2. Sur la machine, vérifiez ce que l'agent détecte :

   ```bash
   maillon-agent info
   ```

3. Inscrivez-la ; le jeton est demandé au clavier :

   ```bash
   maillon-agent enroll --server https://api.<votre-domaine>
   ```

Le serveur répond avec le niveau attribué (A, B ou C) ou la raison pour
laquelle la machine n'est pas éligible.

## Garder la machine connectée

```bash
maillon-agent run
```

L'agent ouvre une connexion sortante vers le serveur, envoie un signal toutes
les 10 secondes et se reconnecte seul après une coupure (attente de 1 s, 2 s,
4 s… jusqu'à 60 s). Il s'arrête de lui-même dans trois cas, avec un code de sortie :

| Code | Cause | Que faire |
|---|---|---|
| 3 | Jeton refusé : machine retirée de l'espace fournisseur | `maillon-agent enroll --force` avec un nouveau jeton |
| 4 | Machine suspendue par l'administrateur | Contacter l'équipe Maillon |
| 5 | Un autre agent utilise le même jeton | N'en lancer qu'un par machine |

### Lancer l'agent au démarrage (Linux)

Créez `~/.config/systemd/user/maillon-agent.service` :

```ini
[Unit]
Description=Agent Maillon
After=network-online.target

[Service]
ExecStart=%h/.local/bin/maillon-agent run
Restart=on-failure
RestartPreventExitStatus=3 4 5
RestartSec=10

[Install]
WantedBy=default.target
```

Puis :

```bash
systemctl --user daemon-reload
systemctl --user enable --now maillon-agent
loginctl enable-linger "$USER"      # garde l'agent actif sans session ouverte
journalctl --user -u maillon-agent -f
```

### Lancer l'agent au démarrage (Windows)

Dans PowerShell :

```powershell
$Agent = "$env:LOCALAPPDATA\Maillon\agent\venv\Scripts\maillon-agent.exe"
$Action = New-ScheduledTaskAction -Execute $Agent -Argument "run"
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit 0
Register-ScheduledTask -TaskName "Maillon agent" -Action $Action -Trigger $Trigger -Settings $Settings
```

## Quand la machine travaille

Le propriétaire garde la main. Deux réglages, cumulables :

| Réglage | Effet |
|---|---|
| `MAILLON_HOURS=18-08` | Seulement entre 18 h et 8 h (heure locale). Plusieurs plages : `12:30-14,20-07` |
| `MAILLON_IDLE_ONLY=1` | Seulement quand la machine n'est pas utilisée : au-delà de `MAILLON_IDLE_CPU_PERCENT` (30 % par défaut) de processeur hors Maillon, l'agent se met en pause ; il reprend après `MAILLON_IDLE_MINUTES` (2 par défaut) de calme |

En pause, l'agent le signale au serveur, qui ne lui confie plus rien, et
décharge le modèle pour rendre la mémoire vive. Une tâche déjà commencée va à
son terme (quelques secondes). `maillon-agent info` affiche le réglage en cours.

Exemple pour un poste de bureau, utilisé le soir et la nuit, et seulement s'il
est libre : `MAILLON_HOURS=18-07 MAILLON_IDLE_ONLY=1 maillon-agent run`.

## Modèles

Le serveur indique les modèles que la machine peut servir : selon la mémoire
du GPU, ou, pour les modèles légers, selon la mémoire vive. L'agent les
télécharge seul (de 1 à 5 Go selon le modèle),
vérifie leur empreinte SHA-256, puis les annonce. Un téléchargement interrompu
reprend là où il s'était arrêté. Les modèles sont rangés dans le dossier
`models` de la configuration.

## Autres commandes

| Commande | Effet |
|---|---|
| `maillon-agent run -v` | Comme `run`, avec un journal détaillé |
| `maillon-agent status` | État de la machine vu par le serveur ; signale si elle a été retirée |
| `maillon-agent forget` | Efface l'inscription locale (retirez aussi la machine dans l'espace fournisseur) |
| `maillon-agent enroll --force ...` | Réinscrit une machine déjà inscrite, avec un nouveau jeton |

## Conditions d'éligibilité

| Niveau | Matériel | Ce qu'il sert |
|---|---|---|
| A | GPU de 24 Go et plus, 16 Go de RAM, 50 Go libres | Tous les modèles |
| B | GPU de 12 à 23 Go, 16 Go de RAM, 50 Go libres | Modèles moyens et légers |
| C | GPU de 8 à 11 Go, 16 Go de RAM, 50 Go libres | Modèles de 7-8 milliards de paramètres et légers |
| CPU | Sans GPU suffisant : 4 cœurs, 8 Go de RAM, 20 Go libres | Modèles légers, sur processeur |

Le serveur fait foi ; `maillon-agent info` donne une estimation. À libre égal,
une tâche va d'abord à une machine GPU : elle répond plus vite. Les machines CPU
prennent le relais quand les GPU sont occupés, ou servent seules les modèles
légers là où il n'y a pas de GPU.

## Où sont les fichiers

| Système | Configuration (contient le jeton d'agent) |
|---|---|
| Linux | `~/.config/maillon-agent/config.json`, lisible par vous seul |
| Windows | `%APPDATA%\Maillon\agent\config.json` |

La variable `MAILLON_AGENT_HOME` change cet emplacement.

## Sécurité

- HTTPS obligatoire vers le serveur ; `http://` n'est accepté que vers `localhost`.
- Le jeton d'agent n'est jamais affiché. Si la machine est retirée dans
  l'espace fournisseur, il cesse de fonctionner immédiatement.

## Développement

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest
```
