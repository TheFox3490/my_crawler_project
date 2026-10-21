"""
Offline checks of reader.read_html (content the caller already has; no network).

    python -m reader.test_read_html
"""
from __future__ import annotations

import sys

from reader.core import read_html

PARA = ("The outage began when a configuration change was pushed to every region at once. Engineers rolled "
        "it back after forty minutes and added a staged rollout with automatic health checks. ")
RU = ("Сбой начался после того, как изменение конфигурации выкатили сразу во все регионы. Инженеры откатили его "
      "через сорок минут и добавили поэтапную выкладку с автоматическими проверками. ")


def article(body: str, head: str = "") -> str:
    return (f"<html><head>{head}<title>Incident report</title></head><body><nav>Home | Blog | Careers</nav>"
            f"<article><h1>Incident report</h1>{body}</article><footer>© Example Inc.</footer></body></html>")


def minimal_pdf(lines: list[str]) -> bytes:
    """A one-page PDF with a text layer (Helvetica), xref offsets computed so pypdf reads it cleanly."""
    text = "BT /F1 11 Tf 50 780 Td 14 TL " + " ".join(f"({l}) '" for l in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


GOOGLE_STATUS = ("<html><head><title>Google Cloud Status Dashboard</title></head><body><h1>Incident #1</h1><table>"
                 "<tr><th>Date</th><th>Time</th><th>Description</th></tr>"
                 f"<tr><td>1 Feb 2018</td><td>10:00</td><td><p>ISSUE SUMMARY</p><p>{PARA * 12}</p></td></tr>"
                 "</table></body></html>")


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'  ' + detail if detail and not ok else ''}")
    return ok


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    results = []

    r = read_html(article(f"<p>{PARA * 4}</p>"), "https://example.com/blog/outage")
    v = r["validation"]
    results.append(check("plain HTML string", PARA.strip() in r["markdown"] and v["ok"]
                         and r["engine_used"] == "provided" and "Careers" not in r["markdown"], str(v)))

    r = read_html(article(f"<p>{RU * 4}</p>", '<meta charset="windows-1251">').encode("cp1251"))
    results.append(check("cp1251 bytes, charset in <meta>, no URL", RU.strip() in r["markdown"], r["markdown"][:80]))

    r = read_html(article(f"<p>{RU * 4}</p>").encode("koi8-r"), content_type="text/html; charset=koi8-r")
    results.append(check("koi8-r bytes, charset from content_type", RU.strip() in r["markdown"], r["markdown"][:80]))

    html = article(f"<div id='summary'><p>{PARA * 2}</p></div><div class='ad'><p>Buy our product now!</p></div>")
    r = read_html(html, target_selector="#summary")
    results.append(check("target_selector keeps only the chosen region",
                         PARA.strip() in r["markdown"] and "Buy our product" not in r["markdown"], r["markdown"][:120]))

    r = read_html(GOOGLE_STATUS, "https://status.cloud.google.com/incident/compute/1")
    results.append(check("domain rule chosen by URL", r["validation"]["rule"] == "google_status"
                         and "ISSUE SUMMARY" in r["markdown"], str(r["validation"]["rule"])))

    for archived in ("https://web.archive.org/web/20180203120000id_/https://status.cloud.google.com/incident/compute/1",
                     "http://web.archive.org/web/2018/status.cloud.google.com/incident/compute/1"):
        r = read_html(GOOGLE_STATUS, archived)
        results.append(check(f"domain rule through a Wayback address ({archived[:40]}...)",
                             r["validation"]["rule"] == "google_status", str(r["validation"]["rule"])))

    lines = [f"Line {i}: the storage cluster lost quorum and writes were rejected." for i in range(20)]
    r = read_html(minimal_pdf(lines), "https://example.com/report.pdf")
    results.append(check("PDF bytes", r["validation"]["mode"] == "pdf" and "lost quorum" in r["markdown"],
                         f"mode={r['validation']['mode']} {r['markdown'][:80]!r}"))

    pipeline_pdf = ("<!-- source:pdf --><html><head><title>Report</title></head><body><article>"
                    + "".join(f"<p>{PARA}</p>" for _ in range(6)) + "</article></body></html>")
    r = read_html(pipeline_pdf, "https://example.com/report.pdf")
    results.append(check("pipeline's PDF-as-HTML format", r["markdown"].count("staged rollout") == 6,
                         r["markdown"][:80]))

    r = read_html("<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>",
                  "https://example.com/post/1")
    results.append(check("bot wall page fails validation", not r["validation"]["ok"]
                         and "bot_challenge" in r["validation"]["reasons"], str(r["validation"]["reasons"])))

    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
