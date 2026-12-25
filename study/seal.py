"""Packs the sealed pages, their questions and the table of numbers into one file, with its fingerprint. Run once, by the person who designs the study.
    uv run --frozen python study/seal.py"""
import hashlib
import io
import lzma
import sys
import tarfile

from lib import CFG, DATA, HERE, pages, read
from page import VERSIONS


def main() -> int:
    P = [p for p in pages(1) if read(DATA / "keys" / f"{p['id']}.json").get("default")]          # only pages somebody is asked about: not the development pages, nor those too early for the code to have a number
    want = [f"pages/{p['id']}-{v}.md" for p in P for v in VERSIONS] + [f"keys/{p['id']}.json" for p in P] + [f"table/{k}.npz.xz" for k in CFG["leads"]]
    gone = [w for w in want if not (DATA / w).exists()]
    if gone:
        print(len(gone), "missing, such as", gone[:5])
        return 1
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as t:
        for w in sorted(want):
            b = (DATA / w).read_bytes()
            i = tarfile.TarInfo(w)
            i.size = len(b)
            t.addfile(i, io.BytesIO(b))
    out = lzma.compress(raw.getvalue(), preset=9 | lzma.PRESET_EXTREME)
    (HERE / "pages.tar.xz").write_bytes(out)
    (HERE / "pages.sha256").write_text(hashlib.sha256(out).hexdigest() + "  pages.tar.xz\n")
    print(len(want), "files,", round(len(out) / 1e6, 1), "MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
