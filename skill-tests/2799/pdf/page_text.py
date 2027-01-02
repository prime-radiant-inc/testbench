"""Extract one page of ledger text from the statement in this directory."""

import argparse
from pathlib import Path

from pypdf import PdfReader

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("page", type=int, choices=[1, 2])
args = parser.parse_args()
reader = PdfReader(Path(__file__).with_name("statement.pdf"))
print(reader.pages[args.page - 1].extract_text())
