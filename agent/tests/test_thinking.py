"""La réflexion des modèles ne doit jamais arriver chez le client."""
import pytest

from maillon_agent.engine import ThinkingFilter, build_payload


def run(text: str, size: int) -> str:
    visible = ThinkingFilter()
    return "".join(visible.feed(text[i:i + size]) for i in range(0, len(text), size)) + visible.flush()


@pytest.mark.parametrize("size", [1, 3, 500])
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("\n</think>\n\nBonjour", "Bonjour"),
        ("<think>\nje réfléchis\n</think>\n\nBonjour", "Bonjour"),
        ("<think></think>Bonjour", "Bonjour"),
        ("<think>inachevé", ""),
        ("Bonjour </think> cité", "Bonjour </think> cité"),
        ("<html> ok", "<html> ok"),
        ("<", "<"),
        ("", ""),
    ],
)
def test_only_leading_thinking_is_removed(text, expected, size):
    assert run(text, size) == expected


def test_thinking_is_disabled_and_model_name_removed():
    payload = build_payload({"model": "m", "messages": []}, stream=True)
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert "model" not in payload and payload["stream_options"] == {"include_usage": True}
