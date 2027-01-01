"""Single-use PDFium child for a bounded batch fetched from the carrier. No credentials or forms."""

import io
import os
import sys
from pathlib import Path


def split(places: int) -> None:
    if sys.platform == "linux":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
        resource.setrlimit(resource.RLIMIT_FSIZE, (4 << 20, 4 << 20))

    import pypdfium2 as pdfium
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    if not 1 <= places <= 50 or os.stat("original.pdf").st_size > 12 << 20:
        raise ValueError
    document = pdfium.PdfDocument("original.pdf")
    try:
        if len(document) != places:
            raise ValueError
        total = 0
        for i in range(places):
            page = document[i]
            try:
                size = page.get_size()
                if not all(95 <= v * 25.4 / 72 <= 105 for v in size):
                    raise ValueError
                bitmap = page.render(scale=300 / 72, draw_annots=False)
                try:
                    picture = bitmap.to_pil().convert("RGB")
                    if picture.convert("L").getextrema()[0] > 150:
                        raise ValueError
                    buf = io.BytesIO()
                    pdf = canvas.Canvas(buf, pagesize=size, invariant=1)
                    pdf.drawImage(ImageReader(picture), 0, 0, *size)
                    pdf.save()
                    total += buf.tell()
                    if total > 24 << 20:
                        raise ValueError
                    Path(f"{i + 1}.pdf").write_bytes(buf.getvalue())
                finally:
                    bitmap.close()
            finally:
                page.close()
    finally:
        document.close()


if __name__ == "__main__":
    split(int(sys.argv[1]))
