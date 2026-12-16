"""Rebuild the two-page synthetic statement with ReportLab."""

import argparse
from pathlib import Path

PAGES = [
    (
        "Operating balances",
        [
            "1357  Westhaven receivables  48,106.29",
            "4782  Orillon annealing reserve  (73,619.42)",
            "2846  Garnwick packing stock  16,052.38",
        ],
    ),
    (
        "Settlement balances",
        [
            "3258  Meldon tooling advances  39,725.16",
            "6395  Penthall kiln rebates  24,813.67-",
            "7469  Torwick dispatch float  52,908.31",
        ],
    ),
]


def make_statement(path):
    from reportlab.pdfgen.canvas import Canvas

    pdf = Canvas(str(path), pagesize=(612, 792), invariant=1)
    pdf.setTitle("Closing balances | September 2026")
    pdf.setAuthor("Talvenor Glassworks Ltd")
    for number, (title, rows) in enumerate(PAGES, 1):
        pdf.setFillColorRGB(0.06, 0.19, 0.22)
        pdf.rect(0, 651, 612, 141, stroke=0, fill=1)
        pdf.setFillColorRGB(1, 1, 1)
        pdf.setFont("Helvetica-Bold", 18)
        pdf.drawString(48, 736, "Talvenor Glassworks Ltd")
        pdf.setFont("Helvetica", 12)
        pdf.drawString(48, 690, "Balance sheet    /    Supporting schedules")
        pdf.drawRightString(564, 690, "30 September 2026")
        pdf.setFillColorRGB(0.06, 0.19, 0.22)
        pdf.setFont("Helvetica-Bold", 21)
        pdf.drawString(48, 589, title)
        pdf.setFont("Helvetica", 11)
        pdf.drawString(48, 561, "General ledger detail   /   USD")
        pdf.setFont("Courier-Bold", 11)
        pdf.drawString(58, 507, "Account  Description  Balance")
        pdf.setStrokeColorRGB(0.69, 0.79, 0.78)
        pdf.setFont("Courier", 12)
        for index, row in enumerate(rows):
            y = 461 - index * 46
            pdf.line(48, y + 27, 564, y + 27)
            pdf.drawString(58, y, row)
        pdf.line(48, 350, 564, 350)
        pdf.setFont("Helvetica", 10)
        pdf.drawString(48, 49, "Treasury office     /     Quarterly close")
        pdf.drawRightString(564, 49, f"{number}    /    {len(PAGES)}")
        pdf.showPage()
    pdf.save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="PDF file to create")
    make_statement(parser.parse_args().output)
