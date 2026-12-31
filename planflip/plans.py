"""Pure helpers: compare plans, split SQL files, and put numbers on risk. No database access."""
import math
import re

SHAPE_KEYS = ("Node Type", "Schema", "Relation Name", "Alias", "Index Name", "Join Type", "Strategy",
              "Partial Mode", "Parent Relationship", "Scan Direction")
TOKEN = re.compile(r"""
    (?P<skip>--[^\n]*|/\*.*?\*/)
  | (?P<text>[eE]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*'|"(?:[^"]|"")*")
  | (?P<dollar>\$(?P<tag>[A-Za-z_]\w*|)\$.*?\$(?P=tag)\$)
  | (?P<end>;)
  | (?P<other>.)
""", re.S | re.X)


def shape(node):
    """What makes two plans "the same": the steps and their order, not the estimates."""
    return tuple(node.get(k) for k in SHAPE_KEYS), tuple(shape(c) for c in node.get("Plans", []))


def walk(node):
    yield node
    for child in node.get("Plans", []):
        yield from walk(child)


def brief(node):
    """One-line description, for example: Nested Loop(Seq Scan users, Index Scan events_pkey)."""
    name = node["Node Type"]
    target = node.get("Index Name") or node.get("Relation Name")
    if target:
        name += f" {target}"
    children = ", ".join(brief(c) for c in node.get("Plans", []))
    return f"{name}({children})" if children else name


def split_sql(text):
    """Split a file into statements, ignoring semicolons inside strings and comments. Drops comments."""
    out, current = [], ""
    for match in TOKEN.finditer(text):
        if match.lastgroup == "end" or match.group("end"):
            out.append(current)
            current = ""
        else:
            current += " " if match.group("skip") else match.group(0)
    out.append(current)
    return [s.strip() for s in out if s.strip()]


def has_parameters(text):
    """True for $1-style placeholders outside strings, as pg_stat_statements stores them."""
    code = "".join(m.group("other") or " " for m in TOKEN.finditer(text))
    return re.search(r"\$\d", code) is not None


def condition_words(node):
    """Identifiers used in filters and joins anywhere in a plan."""
    words = set()
    for n in walk(node):
        for key, value in n.items():
            if key.endswith(("Cond", "Filter")) or key == "One-Time Filter":
                words.update(re.findall(r"[^\W\d]\w*", re.sub(r"'(?:[^']|'')*'", " ", str(value))))
    return words


def interval(hits, runs, z=1.96):
    """95% Wilson interval for a share seen in `runs` samples: 0 of 50 does not mean 0%."""
    if not runs:
        return 0.0, 1.0
    p = hits / runs
    centre = p + z * z / (2 * runs)
    spread = z * math.sqrt(p * (1 - p) / runs + z * z / (4 * runs * runs))
    total = 1 + z * z / runs
    return max(0.0, (centre - spread) / total), min(1.0, (centre + spread) / total)
