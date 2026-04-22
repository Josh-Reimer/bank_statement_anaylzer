"""
Extract plain text from arbitrary PDF bytes using multiple backends.
Tries PyMuPDF first (usually fastest and robust), then pypdf.
"""

from __future__ import annotations

import argparse
import io
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable


@dataclass
class ExtractResult:
    text: str
    method: str | None
    page_count: int
    warnings: list[str]


@dataclass
class TransactionExtractResult:
    transactions: list[dict[str, object]]
    warnings: list[str]


def _extract_pymupdf(data: bytes) -> tuple[str, int]:
    import fitz

    doc = fitz.open(stream=data, filetype="pdf")
    try:
        parts: list[str] = []
        for i in range(len(doc)):
            parts.append(doc.load_page(i).get_text() or "")
        return "\n".join(parts), len(doc)
    finally:
        doc.close()


def _extract_pypdf(data: bytes) -> tuple[str, int]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    parts: list[str] = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
    return "\n".join(parts), len(reader.pages)


def extract_pdf_text(data: bytes) -> ExtractResult:
    warnings: list[str] = []
    backends: list[tuple[str, Callable[[bytes], tuple[str, int]]]] = [
        ("pymupdf", _extract_pymupdf),
        ("pypdf", _extract_pypdf),
    ]
    best: tuple[str, str, int] | None = None
    for name, fn in backends:
        try:
            text, n = fn(data)
            if text.strip():
                return ExtractResult(
                    text=text,
                    method=name,
                    page_count=n,
                    warnings=warnings,
                )
            if best is None:
                best = (name, text, n)
        except Exception as e:
            warnings.append(f"{name}: {e}")
    if best is not None:
        name, text, n = best
        return ExtractResult(
            text=text,
            method=name,
            page_count=n,
            warnings=warnings,
        )
    return ExtractResult(
        text="",
        method=None,
        page_count=0,
        warnings=warnings,
    )


def _split_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def find_statement_year_and_span(lines: list[str]) -> tuple[int, bool]:
    excluded_line_indices = set()
    for i, line in enumerate(lines):
        if "DUE" in line.upper():
            for j in range(max(0, i - 5), min(len(lines), i + 6)):
                excluded_line_indices.add(j)

    candidate_years: list[int] = []
    year_regex = re.compile(r"\b(19\d{2}|20\d{2})\b")
    for i, line in enumerate(lines):
        if i in excluded_line_indices:
            continue
        for year_str in year_regex.findall(line):
            y = int(year_str)
            if 2000 <= y <= date.today().year + 1:
                candidate_years.append(y)

    primary_year = candidate_years[0] if candidate_years else date.today().year
    if candidate_years:
        primary_year = max(set(candidate_years), key=candidate_years.count)

    found_jan = False
    found_dec = False
    date_pattern = re.compile(
        r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}$",
        re.IGNORECASE,
    )
    for line in lines:
        if not date_pattern.match(line):
            continue
        up = line.upper()
        if up.startswith("JAN"):
            found_jan = True
        elif up.startswith("DEC"):
            found_dec = True
    return primary_year, found_jan and found_dec


def get_line_fingerprint(line: str) -> str:
    line = line.strip()
    if re.fullmatch(r"-?\$?[\d,]+\.\d{2}", line):
        return "AMOUNT"
    if re.fullmatch(
        r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}",
        line,
        re.IGNORECASE,
    ):
        return "DATE"
    if re.fullmatch(r"\d{10,}", line):
        return "ID_NUMBER"
    if "thank" in line.lower() or "payment" in line.lower():
        return "THANK_YOU"
    return "TEXT"


def merge_consecutive_text_lines(
    lines: list[str],
    fingerprints: list[str],
) -> tuple[list[str], list[str]]:
    if not lines:
        return [], []
    merged_lines: list[str] = []
    merged_fingerprints: list[str] = []
    i = 0
    while i < len(lines):
        if fingerprints[i] != "TEXT":
            merged_lines.append(lines[i])
            merged_fingerprints.append(fingerprints[i])
            i += 1
            continue
        block = [lines[i]]
        j = i + 1
        while j < len(fingerprints) and fingerprints[j] == "TEXT":
            block.append(lines[j])
            j += 1
        merged_lines.append(" ".join(block))
        merged_fingerprints.append("TEXT")
        i = j
    return merged_lines, merged_fingerprints


def extract_transactions_dynamically(lines: list[str]) -> list[dict[str, object]]:
    primary_year, spans_two_years = find_statement_year_and_span(lines)
    base_fingerprints = [get_line_fingerprint(line) for line in lines]
    lines, fingerprints = merge_consecutive_text_lines(lines, base_fingerprints)

    pattern_counts: dict[tuple[str, ...], int] = {}
    for length in range(3, 6):
        for i in range(len(fingerprints) - length + 1):
            pattern = tuple(fingerprints[i : i + length])
            has_date = any(fp == "DATE" for fp in pattern)
            has_amount = any(fp == "AMOUNT" for fp in pattern)
            has_text = any(fp == "TEXT" for fp in pattern)
            if has_date and has_amount and has_text and pattern[0] == "DATE":
                pattern_counts[pattern] = pattern_counts.get(pattern, 0) + 1
    if not pattern_counts:
        return []

    max_count = max(pattern_counts.values())
    top_patterns = [p for p, c in pattern_counts.items() if c == max_count]
    best_pattern = top_patterns[-1]
    pattern_len = len(best_pattern)

    out: list[dict[str, object]] = []
    i = 0
    while i <= len(lines) - pattern_len:
        fp_slice = tuple(fingerprints[i : i + pattern_len])
        if fp_slice != best_pattern:
            i += 1
            continue
        raw_slice = lines[i : i + pattern_len]
        date_idx = best_pattern.index("DATE")
        amount_idx = best_pattern.index("AMOUNT")
        date_str = raw_slice[date_idx]
        amount_str = raw_slice[amount_idx]
        merchant_indices = [idx for idx, fp in enumerate(best_pattern) if fp == "TEXT"]
        merchant = " ".join(raw_slice[idx] for idx in merchant_indices).strip()
        if not merchant:
            merchant = "(unknown)"
        amount = float(amount_str.replace("$", "").replace(",", ""))

        year = primary_year
        if spans_two_years and date_str.upper().startswith("DEC"):
            year = primary_year - 1
        parsed = datetime.strptime(f"{date_str} {year}", "%b %d %Y")
        out.append(
            {
                "date": parsed.date().isoformat(),
                "merchant": merchant,
                "amount": amount,
            }
        )
        i += pattern_len
    return out


def extract_pdf_transactions(data: bytes) -> TransactionExtractResult:
    text_result = extract_pdf_text(data)
    if text_result.method is None:
        return TransactionExtractResult(transactions=[], warnings=text_result.warnings)
    lines = _split_lines(text_result.text)
    transactions: list[dict[str, object]] = []
    warnings = list(text_result.warnings)
    try:
        transactions = extract_transactions_dynamically(lines)
    except Exception as e:
        warnings.append(f"transaction parser: {e}")
    return TransactionExtractResult(transactions=transactions, warnings=warnings)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract text from PDF files to stdout.",
    )
    parser.add_argument(
        "paths",
        nargs="+",
        metavar="PDF",
        help="One or more PDF file paths",
    )
    args = parser.parse_args()
    for path in args.paths:
        with open(path, "rb") as f:
            data = f.read()
        r = extract_pdf_text(data)
        if len(args.paths) > 1:
            print(f"=== {path} ===", file=sys.stderr)
        if r.method:
            print(f"# extractor: {r.method}, pages: {r.page_count}", file=sys.stderr)
        for w in r.warnings:
            print(f"# warning: {w}", file=sys.stderr)
        sys.stdout.write(r.text)
        if r.text and not r.text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
