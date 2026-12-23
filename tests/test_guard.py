"""The checks that stand between the model's answer and the board. Run: python tests/test_guard.py

The first two are ways a model really got it wrong when old messages were replayed through it on 2 October
2026: it invented a card, and it silently skipped an item. The third is a safety net for a wrong board name.
The content is invented, and the tests were written for this public copy.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "live"))
import guard  # noqa: E402


def card(messages, board="repair", title="A card"):
    return {"messages": messages, "board": board, "title": title}


def test_invented_card_is_dropped():
    out, problems, missing = guard.check({"nodes": [card([1]), card([], title="Made up")]}, [1], {"repair"})
    assert [n["title"] for n in out["nodes"]] == ["A card"] and "Made up" in problems[0] and not missing


def test_skipped_message_is_noticed():
    _, _, missing = guard.check({"nodes": [card([1])]}, [1, 2], {"repair"})
    assert missing == [2]                       # the worker then asks the model again, naming message 2


def test_unknown_board_goes_to_loose_threads():
    out, _, _ = guard.check({"nodes": [card([1], board="nonsense")]}, [1], {"repair"})
    assert out["nodes"][0]["board"] == "loose"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok  ", name.removeprefix("test_").replace("_", " "))
