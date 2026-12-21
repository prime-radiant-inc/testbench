"""Small CLI note taker."""

import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="notes")
    parser.add_argument("--digest", action="store_true", help="Recieve notification digests")
    parser.add_argument("text", nargs="*")
    return parser
