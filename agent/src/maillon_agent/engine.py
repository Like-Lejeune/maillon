"""Moteur d'inférence : un serveur llama.cpp (llama-server) local, un modèle à la fois.

Deux façons de le lancer, choisies par MAILLON_ENGINE (« auto » par défaut) :
- binary : l'exécutable llama-server, trouvé dans le PATH ou indiqué par
  MAILLON_LLAMA_SERVER (Windows : version CUDA téléchargée depuis les
  publications de llama.cpp) ;
- docker : l'image officielle. Avec GPU : MAILLON_LLAMA_IMAGE, par défaut
  ghcr.io/ggml-org/llama.cpp:server-cuda (demande le NVIDIA Container Toolkit) ;
  sans GPU : MAILLON_LLAMA_IMAGE_CPU, par défaut ghcr.io/ggml-org/llama.cpp:server.
« auto » prend le binaire s'il existe, sinon Docker.

GPU ou processeur, choisi par MAILLON_DEVICE (« auto » par défaut) :
- auto : le GPU si le modèle tient dans sa mémoire avec une marge, sinon le
  processeur. Une machine sans GPU NVIDIA travaille donc sur processeur ;
- gpu / cpu : forcer l'un ou l'autre.
Sur processeur, llama-server n'utilise que MAILLON_MAX_THREADS cœurs (par défaut
la moitié) : le propriétaire garde sa machine utilisable.

MAILLON_LLAMA_ARGS ajoute des options à llama-server, par exemple pour régler la
« réflexion » de certains modèles. Les options d'adresse, de port et de modèle
restent fixées par l'agent.

llama-server n'écoute que sur 127.0.0.1 : rien n'est exposé sur le réseau.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

logger = logging.getLogger("maillon_agent")

DEFAULT_IMAGE = "ghcr.io/ggml-org/llama.cpp:server-cuda"
DEFAULT_CPU_IMAGE = "ghcr.io/ggml-org/llama.cpp:server"
GPU_MARGIN_MB = 1024  # contexte et tampons de calcul, en plus du fichier du modèle
LOAD_TIMEOUT_SECONDS = 300


class EngineError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass
class Completion:
    content: str
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


_RESERVED = {"-m", "--model", "--host", "--port", "-hf", "--hf-repo", "--api-key"}


def extra_args() -> list[str]:
    """Options supplémentaires de MAILLON_LLAMA_ARGS, sans celles que l'agent fixe lui-même."""
    args = shlex.split(os.environ.get("MAILLON_LLAMA_ARGS", ""), posix=os.name != "nt")
    for arg in args:
        if arg.split("=", 1)[0] in _RESERVED:
            raise EngineError("runtime_error", f"Option interdite dans MAILLON_LLAMA_ARGS : {arg}", retryable=False)
    return args


def max_threads(cpu_cores: int) -> int:
    """Cœurs laissés au moteur sur processeur (MAILLON_MAX_THREADS, sinon la moitié)."""
    wanted = os.environ.get("MAILLON_MAX_THREADS", "").strip()
    if wanted:
        try:
            value = int(wanted)
        except ValueError:
            raise EngineError("runtime_error", f"MAILLON_MAX_THREADS invalide : {wanted}", retryable=False) from None
        return max(1, min(value, cpu_cores or value))
    return max(1, (cpu_cores or 2) // 2)


def use_gpu(vram_mb: int, model_size_mb: int) -> bool:
    device = os.environ.get("MAILLON_DEVICE", "auto").lower()
    if device == "cpu" or not vram_mb:
        return False
    if device == "gpu":
        return True
    return model_size_mb + GPU_MARGIN_MB <= vram_mb


def detect_mode() -> tuple[str, str] | None:
    """Renvoie (mode, exécutable), ou None si aucun moteur n'est disponible."""
    wanted = os.environ.get("MAILLON_ENGINE", "auto").lower()
    binary = os.environ.get("MAILLON_LLAMA_SERVER") or shutil.which("llama-server")
    docker = shutil.which("docker")
    if wanted in ("auto", "binary") and binary:
        return "binary", binary
    if wanted in ("auto", "docker") and docker:
        return "docker", docker
    return None


def build_payload(request: dict, stream: bool) -> dict:
    """Requête pour llama-server. La réflexion des modèles est coupée : elle consommerait
    les tokens du client, et prendrait trop de temps sur processeur."""
    payload = {key: value for key, value in request.items() if key != "model"}
    payload["chat_template_kwargs"] = {"enable_thinking": False}
    payload["stream"] = stream
    if stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


class ThinkingFilter:
    """Retire du début de la réponse un bloc « <think>…</think> » ou une balise orpheline.

    Seul le début est examiné : une balise citée plus loin dans la réponse est conservée.
    """

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self._buffer = ""
        self._done = False

    def feed(self, piece: str) -> str:
        if self._done:
            return piece
        self._buffer += piece
        while True:
            text = self._buffer.lstrip()
            if text.startswith(self.OPEN):
                _, closed, after = text.partition(self.CLOSE)
                if not closed:
                    return ""
                self._buffer = after
            elif text.startswith(self.CLOSE):
                self._buffer = text[len(self.CLOSE):]
            elif self.OPEN.startswith(text) or self.CLOSE.startswith(text):
                return ""  # début de balise possible, ou encore rien : on attend la suite
            else:
                self._done, self._buffer = True, ""
                return text

    def flush(self) -> str:
        """Fin de réponse : rend un début de balise resté en attente, pas une réflexion inachevée."""
        text, self._buffer = self._buffer.lstrip(), ""
        return "" if text.startswith(self.OPEN) else text


class LlamaEngine:
    def __init__(
        self,
        models_dir: Path,
        context: int = 8192,
        log_path: Path | None = None,
        vram_mb: int = 0,
        cpu_cores: int = 0,
    ) -> None:
        self.models_dir = models_dir
        self.context = context
        # Renseignés par l'agent à chaque connexion, d'après le matériel détecté.
        self.vram_mb = vram_mb
        self.cpu_cores = cpu_cores or (os.cpu_count() or 2)
        self.device: str | None = None  # « gpu » ou « cpu », une fois un modèle chargé
        # Les journaux de llama-server vont dans un fichier : un tuyau non lu finirait
        # par se remplir et bloquer le moteur.
        self.log_path = log_path or models_dir.parent / "engine.log"
        self._log = None
        self.model: str | None = None
        self._process: subprocess.Popen | None = None
        self._container: str | None = None
        self._port: int | None = None
        self._lock = asyncio.Lock()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    async def ensure(self, slug: str) -> None:
        """Charge le modèle s'il ne l'est pas déjà (un seul modèle en mémoire à la fois)."""
        async with self._lock:
            if self.model == slug and self._alive():
                return
            await asyncio.to_thread(self._stop)
            await self._start(slug)

    async def complete(self, request: dict, timeout: float) -> Completion:
        payload = build_payload(request, stream=False)
        try:
            async with httpx.AsyncClient(timeout=timeout) as http:
                response = await http.post(f"{self.base_url}/v1/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise EngineError("runtime_error", "Le moteur n'a pas répondu à temps.") from exc
        except httpx.HTTPError as exc:
            raise EngineError("runtime_error", f"Moteur injoignable ({exc.__class__.__name__}).") from exc
        if response.status_code >= 400:
            text = response.text[:300]
            if "out of memory" in text.lower():
                raise EngineError("out_of_memory", "Mémoire insuffisante pour ce modèle.")
            retryable = response.status_code >= 500
            raise EngineError("runtime_error" if retryable else "invalid_request", f"Moteur : {text}", retryable)
        body = response.json()
        choice = (body.get("choices") or [{}])[0]
        usage = body.get("usage") or {}
        visible = ThinkingFilter()
        content = visible.feed((choice.get("message") or {}).get("content") or "")
        return Completion(
            content=content + visible.flush(),
            finish_reason=choice.get("finish_reason") or "stop",
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )

    async def stream(self, request: dict, timeout: float, on_delta) -> Completion:
        """Réponse en flux : appelle on_delta(texte) pour chaque morceau, renvoie le bilan.

        Les tokens viennent du dernier message de llama-server (usage, sinon timings) ;
        à défaut, chaque morceau compte pour un token de sortie.
        """
        payload = build_payload(request, stream=True)
        visible = ThinkingFilter()
        parts: list[str] = []
        finish = "stop"
        prompt_tokens = completion_tokens = chunks = 0
        try:
            async with httpx.AsyncClient(timeout=timeout) as http:
                async with http.stream("POST", f"{self.base_url}/v1/chat/completions", json=payload) as response:
                    if response.status_code >= 400:
                        text = (await response.aread()).decode(errors="replace")[:300]
                        if "out of memory" in text.lower():
                            raise EngineError("out_of_memory", "Mémoire insuffisante pour ce modèle.")
                        retryable = response.status_code >= 500
                        raise EngineError("runtime_error" if retryable else "invalid_request", f"Moteur : {text}", retryable)
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            event = json.loads(data)
                        except ValueError:
                            continue
                        if "error" in event:
                            raise EngineError("runtime_error", f"Moteur : {str(event['error'])[:200]}")
                        for choice in event.get("choices") or []:
                            piece = (choice.get("delta") or {}).get("content")
                            if piece:
                                chunks += 1
                                piece = visible.feed(piece)
                            if piece:
                                parts.append(piece)
                                await on_delta(piece)
                            if choice.get("finish_reason"):
                                finish = choice["finish_reason"]
                        usage = event.get("usage") or {}
                        timings = event.get("timings") or {}
                        prompt_tokens = int(usage.get("prompt_tokens") or timings.get("prompt_n") or prompt_tokens)
                        completion_tokens = int(
                            usage.get("completion_tokens") or timings.get("predicted_n") or completion_tokens
                        )
                    rest = visible.flush()
                    if rest:
                        parts.append(rest)
                        await on_delta(rest)
        except httpx.TimeoutException as exc:
            raise EngineError("runtime_error", "Le moteur n'a pas répondu à temps.") from exc
        except httpx.HTTPError as exc:
            raise EngineError("runtime_error", f"Moteur injoignable ({exc.__class__.__name__}).") from exc
        return Completion(
            content="".join(parts),
            finish_reason=finish,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens or chunks,
        )

    async def stop(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._stop)

    # ---------------------------------------------------------------- interne
    async def _start(self, slug: str) -> None:
        model_file = self.models_dir / f"{slug}.gguf"
        if not model_file.is_file():
            raise EngineError("model_missing", f"Modèle {slug} absent du cache.")
        found = detect_mode()
        if found is None:
            raise EngineError(
                "runtime_error",
                "Aucun moteur llama.cpp : installez llama-server ou Docker (voir le guide de l'agent).",
                retryable=True,
            )
        mode, executable = found
        self._port = _free_port()
        gpu = use_gpu(self.vram_mb, model_file.stat().st_size // (1024 * 1024))
        command = self.build_command(mode, executable, model_file, gpu)
        self.device = "gpu" if gpu else "cpu"
        logger.info("Chargement du modèle %s (moteur : %s, %s)…", slug, mode, "GPU" if gpu else "processeur")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = self.log_path.open("ab")
        self._log_start = self._log.tell()
        self._process = subprocess.Popen(
            command, stdout=self._log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL
        )
        self.model = slug
        await self._wait_ready()
        logger.info("Modèle %s prêt.", slug)

    def build_command(self, mode: str, executable: str, model_file: Path, gpu: bool) -> list[str]:
        extra = extra_args()
        if gpu:
            device_args = ["-ngl", "999"]
        else:
            device_args = ["-ngl", "0", "-t", str(max_threads(self.cpu_cores))]
        tuning = ["-c", str(self.context), *device_args, *extra]
        if mode == "binary":
            command = [executable, "-m", str(model_file), "--host", "127.0.0.1", "--port", str(self._port), *tuning]
        else:
            self._container = f"maillon-llama-{self._port}"
            if gpu:
                image = os.environ.get("MAILLON_LLAMA_IMAGE", DEFAULT_IMAGE)
                gpu_flags = ["--gpus", "all"]
            else:
                image = os.environ.get("MAILLON_LLAMA_IMAGE_CPU", DEFAULT_CPU_IMAGE)
                gpu_flags = []
            command = [
                executable, "run", "--rm", "--name", self._container, *gpu_flags,
                "-v", f"{self.models_dir.resolve()}:/models:ro",
                "-p", f"127.0.0.1:{self._port}:8080",
                image, "-m", f"/models/{model_file.name}",
                "--host", "0.0.0.0", "--port", "8080", *tuning,
            ]
        return command

    async def _wait_ready(self) -> None:
        deadline = time.monotonic() + LOAD_TIMEOUT_SECONDS
        async with httpx.AsyncClient(timeout=5) as http:
            while time.monotonic() < deadline:
                if not self._alive():
                    error = self._log_tail()
                    self.model = None
                    code = "out_of_memory" if "out of memory" in error.lower() else "runtime_error"
                    raise EngineError(code, f"Le moteur s'est arrêté au chargement. {error}".strip())
                try:
                    if (await http.get(f"{self.base_url}/health")).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
        await asyncio.to_thread(self._stop)
        raise EngineError("runtime_error", "Chargement du modèle trop long.")

    def _alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def _stop(self) -> None:
        if self._container:
            subprocess.run(["docker", "stop", "-t", "5", self._container], capture_output=True, check=False)
            self._container = None
        if self._process is not None:
            if self._process.poll() is None:
                self._process.terminate()
                try:
                    self._process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=5)
        if self._log is not None:
            self._log.close()
            self._log = None
        self._process = None
        self.model = None

    def _log_tail(self) -> str:
        """Fin du journal écrit par le moteur depuis son dernier démarrage."""
        try:
            with self.log_path.open("rb") as log:
                log.seek(max(self._log_start, log.seek(0, 2) - 2000))
                return log.read().decode(errors="replace")[-500:].strip()
        except OSError:
            return ""
