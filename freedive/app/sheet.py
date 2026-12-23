"""A spreadsheet as rows of text, to run a taught routine once per line.

CSV and XLSX, read here with the standard library: nothing is opened in Excel,
no formula runs, and only the first sheet's shown values are used. Pure.
"""

from __future__ import annotations

import csv
import datetime
import io
import re
import zipfile
from xml.etree import ElementTree

from i18n import language, tr
from instant import normalize

MAX_BYTES = 5_000_000
MAX_UNZIPPED = 60_000_000
MAX_ROWS = 2000
MAX_COLUMNS = 60
MAX_CELL = 2000  # what one field takes (the brain's limit)
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_DATE_FORMATS = {14, 15, 16, 17, 22}


class SheetError(ValueError):
    """Why a file cannot be used, in the user's words."""


def cell_text(v: object) -> str:
    """One line of text: a line break inside a cell would press Enter in the app."""
    return " ".join(str(v).split())[:MAX_CELL]


def read(name: str, data: bytes) -> tuple[list[str], list[list[str]]]:
    """(headers, rows) of a .csv or .xlsx file. Empty lines are left out."""
    if len(data) > MAX_BYTES:
        raise SheetError(tr("A planilha passa de 5 MB. Divida em partes."))
    low = name.lower()
    if low.endswith(".xlsx"):
        table = _xlsx(data)
    elif low.endswith((".csv", ".txt", ".tsv")):
        table = _csv(data)
    else:
        raise SheetError(tr("Use um arquivo .xlsx ou .csv."))
    table = [[cell_text(c) for c in row[:MAX_COLUMNS]] for row in table]
    table = [row for row in table if any(row)]
    if len(table) < 2:
        raise SheetError(tr("A planilha precisa de uma linha de títulos e pelo menos uma linha de dados."))
    if len(table) - 1 > MAX_ROWS:
        raise SheetError(tr("São mais de {n} linhas. Divida em partes.", n=MAX_ROWS))
    width = max(len(r) for r in table)
    table = [r + [""] * (width - len(r)) for r in table]
    return table[0], table[1:]


def _csv(data: bytes) -> list[list[str]]:
    for enc in ("utf-8-sig", "cp1252"):  # Excel in Portuguese saves the second
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SheetError(tr("Não consegui ler a planilha."))
    first = text.split("\n", 1)[0]
    sep = max(";,\t", key=first.count)
    try:
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=sep))
    except csv.Error:
        raise SheetError(tr("Não consegui ler a planilha.")) from None


def _part(z: zipfile.ZipFile, path: str) -> ElementTree.Element | None:
    try:
        raw = z.read(path)
    except KeyError:
        return None
    if b"<!DOCTYPE" in raw[:4096] or b"<!ENTITY" in raw:  # never in a real one: entity tricks
        raise SheetError(tr("Não consegui ler a planilha."))
    return ElementTree.fromstring(raw)


def _xlsx(data: bytes) -> list[list[str]]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
                raise SheetError(tr("A planilha é grande demais. Divida em partes."))
            book, rels = _part(z, "xl/workbook.xml"), _part(z, "xl/_rels/workbook.xml.rels")
            first = book.find("m:sheets/m:sheet", _NS).get(_REL)
            target = next(r.get("Target") for r in rels if r.get("Id") == first)
            sheet = _part(z, target.lstrip("/") if target.startswith("/") else "xl/" + target)
            strings = _part(z, "xl/sharedStrings.xml")
            styles = _part(z, "xl/styles.xml")
            props = book.find("m:workbookPr", _NS)
            epoch = datetime.datetime(1904, 1, 1) if props is not None and props.get("date1904") in ("1", "true") \
                else datetime.datetime(1899, 12, 30)
            shared = ["".join(t.text or "" for t in _texts(si)) for si in strings] if strings is not None else []
            return _rows(sheet, shared, _date_styles(styles), epoch)
    except SheetError:
        raise
    except Exception:  # noqa: BLE001 - a broken or protected file, whatever broke
        raise SheetError(tr("Não consegui ler a planilha. Se ela tem senha, salve uma cópia sem senha.")) from None


def _texts(node):
    """The text of a cell or shared string, without phonetic hints."""
    for child in node:
        if child.tag.endswith("}t"):
            yield child
        elif child.tag.endswith("}r"):
            yield from _texts(child)


def _date_styles(styles) -> set[int]:
    if styles is None:
        return set()
    custom = {int(f.get("numFmtId")): re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", f.get("formatCode", "")).lower()
              for f in styles.findall("m:numFmts/m:numFmt", _NS)}
    dates = _DATE_FORMATS | {i for i, code in custom.items() if "y" in code or "d" in code}
    return {i for i, xf in enumerate(styles.findall("m:cellXfs/m:xf", _NS)) if int(xf.get("numFmtId", 0)) in dates}


def _column(ref: str) -> int:
    n = 0
    for c in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(c) - 64
    return n - 1


def _rows(sheet, shared: list[str], dates: set[int], epoch) -> list[list[str]]:
    out = []
    for row in sheet.iterfind("m:sheetData/m:row", _NS):
        cells: list[str] = []
        for i, c in enumerate(row.iterfind("m:c", _NS)):
            at = _column(c.get("r")) if c.get("r") else i
            if at >= MAX_COLUMNS:
                break
            cells += [""] * (at + 1 - len(cells))
            v, kind = c.findtext("m:v", "", _NS), c.get("t", "n")
            if kind == "s":
                v = shared[int(v)] if v else ""
            elif kind == "inlineStr":
                v = "".join(t.text or "" for t in _texts(c.find("m:is", _NS)))
            elif kind == "b":
                v = tr("sim") if v == "1" else tr("não")
            elif kind == "e":
                v = ""
            elif kind == "n" and v:
                v = _date(float(v), epoch) if int(c.get("s", 0)) in dates else number(v)
            cells[at] = v
        out.append(cells)
        if len(out) > MAX_ROWS * 2:
            break
    return out


def _date(days: float, epoch) -> str:
    d = epoch + datetime.timedelta(seconds=round(days * 86400))
    day = d.strftime("%m/%d/%Y" if language() == "en" else "%d/%m/%Y")
    return day + d.strftime(" %H:%M") if (d.hour or d.minute) else day


def number(raw: str) -> str:
    """12345.0 -> "12345", 0.1+0.2 -> "0,3": as the sheet shows it, no more digits than Excel has."""
    v = float(raw)
    text = str(int(v)) if v == int(v) and abs(v) < 1e15 else f"{v:.15g}"
    return text if language() == "en" else text.replace(".", ",")


def match(steps: list[dict], headers: list[str]) -> list[dict]:
    """The routine's typed fields and the column each one takes: the header
    with the field's name, else one that contains it; -1 keeps what was taught."""
    out, used = [], set()
    heads = [normalize(h) for h in headers]
    for i, s in enumerate(steps):
        if s.get("action") != "type":
            continue
        name = s.get("title") or s.get("label") or s.get("id") or ""
        key = normalize(name)
        free = [(c, h) for c, h in enumerate(heads) if c not in used and h and key]
        same = [c for c, h in free if h == key]
        close = [c for c, h in free if min(len(h), len(key)) >= 3 and (h in key or key in h)]
        col = (same or close or [-1])[0]
        used.add(col)
        out.append({"step": i, "name": name, "taught": s.get("value", ""), "column": col})
    return out


def filled(steps: list[dict], columns: dict[int, int], row: list[str]) -> list[dict]:
    """The routine's steps with this line's values in the fields that take a column."""
    return [dict(s, value=row[columns[i]]) if i in columns else s for i, s in enumerate(steps)]


def report(headers: list[str], rows: list[list[str]], results: list[tuple[str, str]]) -> bytes:
    """What happened to each line, as a CSV Excel opens: the line's number in
    the file, its first column, the result and why."""
    def safe(v: str) -> str:
        return "'" + v if v[:1] in ("=", "@", "+", "-") and not re.fullmatch(r"[+-]?[\d.,]+", v) else v

    out = io.StringIO(newline="")
    w = csv.writer(out, delimiter=";" if language() != "en" else ",")
    w.writerow([tr("Linha"), safe(headers[0]), tr("Resultado"), tr("Detalhe")])
    for i, row in enumerate(rows):
        status, why = results[i] if i < len(results) else ("pending", "")
        word = {"ok": tr("feita"), "failed": tr("não terminou"), "pending": tr("não começou")}[status]
        w.writerow([i + 2, safe(row[0]), word, safe(why)])
    return out.getvalue().encode("utf-8-sig")
