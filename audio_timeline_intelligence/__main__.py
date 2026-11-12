import argparse
import json
from dataclasses import asdict
from pathlib import Path
from zipfile import BadZipFile

from docx.opc.exceptions import PackageNotFoundError
from lxml.etree import XMLSyntaxError

from .parser import parse_docx


def main():
    cli = argparse.ArgumentParser(description="Extract ATI review data from a production DOCX.")
    cli.add_argument("document", type=Path)
    cli.add_argument("--narration-only", action="store_true", help="Import a DOCX containing only the spoken script.")
    args = cli.parse_args()
    try:
        result = parse_docx(args.document, narration_only=args.narration_only)
    except (OSError, ValueError, BadZipFile, KeyError, PackageNotFoundError, XMLSyntaxError) as error:
        cli.exit(1, f"Could not read production document: {error}\n")
    print(json.dumps(asdict(result), indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
