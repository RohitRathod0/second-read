"""Builds small PDFs for the tests, with wrapped lines like a real one."""
import textwrap


def make_pdf(pages):
    """pages: a list of lists of lines."""
    def esc(line):
        return line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(f'{4 + 2 * n} 0 R' for n in range(len(pages)))}] >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    for n, lines in enumerate(pages):
        body = "BT /F1 10 Tf 14 TL 50 780 Td " + " ".join(f"({esc(line)}) Tj T*" for line in lines) + " ET"
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {5 + 2 * n} 0 R "
                       "/Resources << /Font << /F1 3 0 R >> >> >>")
        objects.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
    out, at = "%PDF-1.4\n", []
    for n, o in enumerate(objects, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n"
    table = "".join(f"{a:010d} 00000 n \n" for a in at)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{out.index('xref') if 'xref' in out else len(out)}\n%%EOF"
    return out.encode("latin-1")


def wrap(paragraphs, width=78, per_page=22):
    """Wrap paragraphs into pages, with a header and a page number on each."""
    lines = [l for p in paragraphs for l in textwrap.wrap(p, width)]
    pages = [lines[i:i + per_page] for i in range(0, len(lines), per_page)]
    return [["Confidential draft", *p, f"Page {n} of {len(pages)}"] for n, p in enumerate(pages, 1)]
