"""add-hf : choix du fichier sur un dépôt Hugging Face."""
import pytest

from app.cli import pick_hf_file

TREE = [
    {"path": "README.md", "size": 10},
    {"path": "Qwen3-1.7B-Q4_K_M.gguf", "size": 1_282_439_264, "lfs": {"oid": "a" * 64, "size": 1_282_439_264}},
    {"path": "Qwen3-1.7B-Q8_0.gguf", "size": 1_834_426_016, "lfs": {"oid": "b" * 64, "size": 1_834_426_016}},
    {"path": "mmproj-Q4_K_M.gguf", "size": 5, "lfs": {"oid": "c" * 64, "size": 5}},
]


def test_picks_the_requested_quantisation():
    assert pick_hf_file(TREE, "q4_k_m")["lfs"]["oid"] == "a" * 64


def test_unknown_quantisation_lists_the_files():
    with pytest.raises(ValueError, match="Qwen3-1.7B-Q8_0.gguf"):
        pick_hf_file(TREE, "Q5_K_M")


def test_file_without_checksum_is_refused():
    with pytest.raises(ValueError, match="Empreinte absente"):
        pick_hf_file([{"path": "m-Q4_K_M.gguf", "size": 1}], "Q4_K_M")
