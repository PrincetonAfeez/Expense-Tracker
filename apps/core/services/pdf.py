"""PDF generation helpers for receipts and reports."""

from __future__ import annotations

"""A tiny, dependency-free PDF writer.

Produces a valid single-stream PDF with left-aligned text lines. This keeps the
export pipeline runnable without a heavyweight PDF dependency; swap in reportlab
or weasyprint later behind the same ``render_lines`` entrypoint.
"""


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def render_lines(title: str, lines: list[str]) -> bytes:
    ops = []
    y = 750
    ops.append(f"BT /F1 14 Tf 50 {y} Td ({_escape(title)}) Tj ET")
    y -= 26
    for line in lines:
        if y < 50:
            break
        ops.append(f"BT /F1 10 Tf 50 {y} Td ({_escape(line)}) Tj ET")
        y -= 14
    content = "\n".join(ops).encode("latin-1", "replace")

    objects = [
        b"<</Type /Catalog /Pages 2 0 R>>",
        b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
        b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] " b"/Contents 4 0 R /Resources <</Font <</F1 5 0 R>>>>>>",
        b"<</Length %d>>\nstream\n%s\nendstream" % (len(content), content),
        b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>",
    ]

    pdf = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref_pos = len(pdf)
    pdf += b"xref\n0 %d\n" % (len(objects) + 1)
    pdf += b"0000000000 65535 f \n"
    for off in offsets:
        pdf += b"%010d 00000 n \n" % off
    pdf += b"trailer <</Size %d /Root 1 0 R>>\n" % (len(objects) + 1)
    pdf += b"startxref\n%d\n%%%%EOF" % xref_pos
    return pdf
