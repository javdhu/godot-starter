import re
import textwrap

_REF = re.compile(r"\[(method|member|signal|constant|enum|annotation|param|constructor|operator|theme_item)\s+([^\]]+)\]")


def bbcode_to_md(t: str) -> str:
    if not t:
        return ""
    t = textwrap.dedent(t.replace("\r", "")).strip("\n")
    t = re.sub(r"^\t+", "", t, flags=re.M)

    def codeblocks(m):
        body = m.group(1)
        gd = re.search(r"\[gdscript[^\]]*\](.*?)\[/gdscript\]", body, re.S)
        inner = gd.group(1) if gd else re.sub(r"\[/?(csharp|text)[^\]]*\]", "", body)
        return "\n```gdscript\n" + textwrap.dedent(inner).strip("\n") + "\n```\n"

    t = re.sub(r"\[codeblocks\](.*?)\[/codeblocks\]", codeblocks, t, flags=re.S)
    t = re.sub(r"\[codeblock[^\]]*\](.*?)\[/codeblock\]",
               lambda m: "\n```gdscript\n" + textwrap.dedent(m.group(1)).strip("\n") + "\n```\n", t, flags=re.S)
    t = re.sub(r"\[code\](.*?)\[/code\]", r"`\1`", t, flags=re.S)
    t = re.sub(r"\[kbd\](.*?)\[/kbd\]", r"`\1`", t, flags=re.S)
    t = re.sub(r"\[b\](.*?)\[/b\]", r"**\1**", t, flags=re.S)
    t = re.sub(r"\[i\](.*?)\[/i\]", r"*\1*", t, flags=re.S)
    t = re.sub(r"\[u\](.*?)\[/u\]", r"\1", t, flags=re.S)
    t = re.sub(r"\[url=([^\]]+)\](.*?)\[/url\]", r"[\2](\1)", t, flags=re.S)
    t = re.sub(r"\[url\](.*?)\[/url\]", r"\1", t, flags=re.S)
    t = _REF.sub(lambda m: f"`{m.group(2)}" + ("()`" if m.group(1) in ("method", "constructor") else "`"), t)
    t = t.replace("[br]", "\n").replace("[lb]", "[").replace("[rb]", "]")
    t = re.sub(r"\[([A-Z@][A-Za-z0-9_]*)\]", r"`\1`", t)
    t = re.sub(r"\[/?(center|color[^\]]*|font[^\]]*)\]", "", t)
    return t.strip()


def split_ident(s: str) -> list[str]:
    s = s.lstrip("@_.")
    parts = []
    for chunk in re.split(r"[_.\s]+", s):
        parts += re.findall(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+[A-Za-z]?|[A-Z]+", chunk)
    return [p.lower() for p in parts if p]


def symbol_variants(s: str) -> list[str]:
    """Forms an identifier can be matched by under unicode61: whole squashed
    token plus its camel/snake parts. CharacterBody3D -> characterbody3d character body 3d."""
    if not s:
        return []
    squashed = re.sub(r"[^A-Za-z0-9]", "", s).lower()
    return [squashed] + split_ident(s)
