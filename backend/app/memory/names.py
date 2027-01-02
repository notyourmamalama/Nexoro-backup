"""What a chat is called when nobody named it: the start of its first message. No model is asked."""

from app.workspace_names import UNCLEAN

MAX_NAME = 60


def chat_name(text: str) -> str | None:
    """The first line with a letter or digit, without hidden characters and cut at a whole word."""
    for line in text.splitlines():
        seen = "".join(
            " " if ch == "\t" else "" if any(a <= ord(ch) <= b for a, b in UNCLEAN) else ch
            for ch in line
        )
        name = " ".join(seen.split())
        if not any(ch.isalnum() for ch in name):
            continue
        if len(name) <= MAX_NAME:
            return name
        words = name[: MAX_NAME + 1].rpartition(" ")[0]  # a word that ends exactly here stays
        return (words or name[:MAX_NAME]).rstrip(" ,;:-") + "…"
    return None
