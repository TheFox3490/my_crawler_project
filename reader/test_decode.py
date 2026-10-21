"""
Offline check of reader.fetch.decode_html on Russian text in legacy encodings.

    python -m reader.test_decode
"""
from __future__ import annotations

import sys

from reader.fetch import decode_html

TEXT = ("Это тестовая статья о работе с кодировками. Съешь же ещё этих мягких французских булок, да выпей чаю. "
        "Ёлка, щука, объявление и подъезд проверяют редкие буквы. ") * 12


def page(encoding: str, meta: str = "") -> bytes:
    return f"<html><head>{meta}<title>Проверка</title></head><body><p>{TEXT}</p></body></html>".encode(encoding)


# name: (bytes, charset from the Content-Type header or None)
CASES = {
    "header cp1251": (page("cp1251"), "windows-1251"),
    "meta cp1251": (page("cp1251", '<meta charset="windows-1251">'), None),
    "http-equiv koi8-r": (page("koi8-r", '<meta http-equiv="Content-Type" content="text/html; charset=koi8-r">'), None),
    "undeclared cp1251": (page("cp1251"), None),
    "undeclared koi8-r": (page("koi8-r"), None),
    "header says utf-8, bytes cp1251": (page("cp1251", '<meta charset="windows-1251">'), "utf-8"),
    "undeclared utf-8": (page("utf-8"), None),
    "utf-8 BOM": (b"\xef\xbb\xbf" + page("utf-8"), None),
    "unknown charset name": (page("utf-8", '<meta charset="x-no-such-charset">'), None),
}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    failed = 0
    for name, (data, header) in CASES.items():
        ok = TEXT in decode_html(data, header)
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
