"""Owner, 2026-11-29: openACE is a generic implementation; printer- or model-specific behaviour lives
in the target adapters, and no part of it (core or adapter) is tied to one screen product. A screen
uses openACE's published interface. This test keeps WM+ ("WonderMaker+") names out of the code.

"Wondermaker" alone is the ZR-Ultra's maker and is allowed in the ZR-Ultra target files. Comments are
not checked; docstrings and code are.

KNOWN is the remaining debt, each entry tied to its tracker task. It must only shrink."""
import io
import pathlib
import re
import tokenize

ROOT = pathlib.Path(__file__).resolve().parents[2]
PRODUCT = re.compile(r"WM\+|\bWMP|_WMP|wmplus|wmp[-_ ]|WonderMaker\+|Wondermaker\+", re.I)
KNOWN = {
}


def _uses():
    for base in ("openace", "klipper/extras"):
        for path in sorted((ROOT / base).rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            with open(path, "rb") as handle:
                for tok in tokenize.tokenize(handle.readline):
                    if tok.type == tokenize.COMMENT:
                        continue
                    for match in PRODUCT.finditer(tok.string):
                        word = re.search(r"[\w+\-]*" + re.escape(match.group(0)) + r"[\w\-]*", tok.string)
                        yield rel, tok.start[0], (word.group(0) if word else match.group(0))


def test_no_screen_product_names_outside_the_known_debt():
    found = list(_uses())
    unknown = [(rel, line, word) for rel, line, word in found
               if not any(rel == k_rel and k_word in word for k_rel, k_word in KNOWN)]
    assert not unknown, "screen product names in openACE code:\n" + "\n".join(
        "%s:%d %s" % entry for entry in unknown)


def test_the_known_debt_is_still_real():  # KNOWN is empty since GEN-01/02; kept for future entries
    """An entry that no longer matches anything must be deleted, so KNOWN only shrinks."""
    found = list(_uses())
    stale = [k for k in KNOWN if not any(rel == k[0] and k[1] in word for rel, _line, word in found)]
    assert not stale, stale
