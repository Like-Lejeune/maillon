"""Niveau d'une machine et règle « cette machine peut-elle servir ce modèle ? ».

Deux familles de machines :

- les machines avec GPU (niveaux A, B, C) servent les modèles selon la mémoire
  de leur carte. Les seuils sont un peu sous les tailles commerciales
  (24, 12, 8 Go), car les pilotes annoncent toujours un peu moins que la
  capacité nominale (par exemple 24 564 Mio pour une carte de 24 Go) ;
- les machines sans GPU suffisant (niveau CPU) servent les modèles légers
  marqués « cpu_ok » dans le catalogue, s'ils tiennent dans leur mémoire vive.

Une machine puissante est une bonne nouvelle, mais elle n'est pas obligatoire :
un ordinateur de bureau ou un portable ordinaire peut participer avec un
petit modèle.
"""

from app.i18n import tr

TIER_THRESHOLDS_MB = (
    ("A", 22_000),  # 24 Go et plus
    ("B", 11_000),  # 12 à 16 Go
    ("C", 7_500),  # 8 Go
)
GPU_TIERS = tuple(tier for tier, _ in TIER_THRESHOLDS_MB)
CPU_TIER = "CPU"

# Machines avec GPU
MIN_RAM_MB = 15_000  # 16 Go de mémoire vive
MIN_DISK_FREE_GB = 50

# Machines sans GPU (ou avec un petit GPU)
CPU_MIN_CORES = 4
CPU_MIN_RAM_MB = 7_500  # 8 Go de mémoire vive
CPU_MIN_DISK_FREE_GB = 20

# Condition SQL partagée par la répartition, la préparation des modèles et la
# route de téléchargement. Alias attendus : m (machines) et md (models).
ELIGIBLE_SQL = (
    "((m.tier IN ('A', 'B', 'C') AND m.vram_mb >= md.min_vram_mb)"
    " OR (m.tier IS NOT NULL AND md.cpu_ok AND m.ram_mb >= md.min_ram_mb))"
)


def gpu_tier(vram_mb: int | None, ram_mb: int | None, disk_free_gb: int | None) -> str | None:
    if not vram_mb or (ram_mb or 0) < MIN_RAM_MB or (disk_free_gb or 0) < MIN_DISK_FREE_GB:
        return None
    for tier, threshold in TIER_THRESHOLDS_MB:
        if vram_mb >= threshold:
            return tier
    return None


def compute_tier(
    vram_mb: int | None, ram_mb: int | None, disk_free_gb: int | None, cpu_cores: int | None = None
) -> str | None:
    """Renvoie A, B, C ou CPU, ou None si la machine ne remplit aucune condition."""
    tier = gpu_tier(vram_mb, ram_mb, disk_free_gb)
    if tier:
        return tier
    if (
        (cpu_cores or 0) >= CPU_MIN_CORES
        and (ram_mb or 0) >= CPU_MIN_RAM_MB
        and (disk_free_gb or 0) >= CPU_MIN_DISK_FREE_GB
    ):
        return CPU_TIER
    return None


def ineligibility_reason(
    vram_mb: int | None, ram_mb: int | None, disk_free_gb: int | None, cpu_cores: int | None = None
) -> str | None:
    if compute_tier(vram_mb, ram_mb, disk_free_gb, cpu_cores):
        return None
    if (cpu_cores or 0) < CPU_MIN_CORES:
        return tr(f"Il faut au moins {CPU_MIN_CORES} cœurs de processeur.", f"At least {CPU_MIN_CORES} CPU cores are required.")
    if (ram_mb or 0) < CPU_MIN_RAM_MB:
        return tr("La machine a moins de 8 Go de mémoire vive.", "The machine has less than 8 GB of RAM.")
    return tr(f"Moins de {CPU_MIN_DISK_FREE_GB} Go libres sur le disque.", f"Less than {CPU_MIN_DISK_FREE_GB} GB free on disk.")


def can_serve(tier: str | None, vram_mb: int | None, ram_mb: int | None, model) -> bool:
    """Même règle que ELIGIBLE_SQL, pour le code Python."""
    if tier is None:
        return False
    if tier in GPU_TIERS and (vram_mb or 0) >= model.min_vram_mb:
        return True
    return bool(model.cpu_ok) and (ram_mb or 0) >= model.min_ram_mb
