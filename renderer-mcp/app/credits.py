"""End-card credit hygiene: the article title page is The Interpreter Foundation's own material, so it is never
credited as "rights unverified" (or any variant). Other images keep whatever credit the script gave them."""
import re

OWN_CREDIT = "Article title page: The Interpreter Foundation"

# a credit/source line that is about the Interpreter article's own title page / screenshot / cover
OWN_ARTICLE = re.compile(
    r"(?:article|interpreter)\b[^.|;]{0,40}?(?:title\s*page|first\s*page|screenshot|cover)"
    r"|(?:title\s*page|first\s*page)\b[^.|;]{0,40}?(?:article|interpreter)"
    r"|title and abstract|interpreter\s*foundation|interpreterfoundation\.org|interpreter\s*:\s*a\s+journal", re.I)
UNVERIFIED = re.compile(
    r"un-?verified|not\s+(?:yet\s+)?verified|rights?\s+(?:unknown|unclear|pending|tbd|to\s+be\s+(?:confirmed|verified|checked))"
    r"|unknown\s+rights?|permission\s+(?:unknown|pending|unclear|needed)|verify\s+rights?|rights?\s+not\s+(?:cleared|confirmed)", re.I)


def is_own_article_material(text: str) -> bool:
    return bool(OWN_ARTICLE.search(text or ""))


def normalize_credit(entry: str) -> str:
    """Own article material with an 'unverified'-style credit becomes the canonical Interpreter Foundation credit."""
    e = entry.strip()
    if e and is_own_article_material(e) and UNVERIFIED.search(e): return OWN_CREDIT
    return e


def normalize_credits(credits: str) -> str:
    """`credits` is the ';'-separated end-card credit string. Returns it with own-material entries fixed and deduplicated."""
    out: list[str] = []
    for part in (credits or "").split(";"):
        c = normalize_credit(part)
        if c and c not in out: out.append(c)
    return "; ".join(out)
