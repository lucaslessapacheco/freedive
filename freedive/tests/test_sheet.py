"""A spreadsheet through a taught routine (app/sheet.py, app/app_lessons.py)."""

import io
import json
import sys
import time
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import freedive_core as core  # noqa: E402
import i18n  # noqa: E402
import sheet  # noqa: E402
from test_lessons import NAME, PASSWORD, SAVE, fd  # noqa: E402, F401

CITY = {"action": "type", "app": "erp", "role": "field", "title": "Cidade", "value": "Porto Alegre"}


@pytest.fixture(autouse=True)
def portuguese():
    before = i18n.language()
    i18n.set_language("pt-BR")
    yield
    i18n.set_language(before)


def xlsx(rows: str, strings: str = "", extra: str = "") -> bytes:
    m = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("xl/workbook.xml", f'{extra}<workbook {m} {r}><sheets><sheet name="A" sheetId="1" r:id="rId7"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                   'relationships"><Relationship Id="rId7" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {m}><sheetData>{rows}</sheetData></worksheet>")
        z.writestr("xl/sharedStrings.xml", f"<sst {m}>{strings}</sst>")
        z.writestr("xl/styles.xml", f'<styleSheet {m}><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>')
    return out.getvalue()


def test_csv_from_excel_in_portuguese_and_in_utf8():
    for data in ("Nome;Cidade\r\nJoão;Osório\r\n;\r\n".encode("cp1252"), "\ufeffNome,Cidade\nJoão,Osório\n".encode()):
        assert sheet.read("a.csv", data) == (["Nome", "Cidade"], [["João", "Osório"]])
    # A line break in a cell would press Enter in the app.
    assert sheet.read("a.csv", b'Nome;Obs\nAna;"linha 1\nlinha 2"\n')[1] == [["Ana", "linha 1 linha 2"]]


def test_xlsx_text_numbers_dates_and_gaps():
    head = '<row><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr"><is><t>Valor</t></is></c><c r="D1" t="str"><v>Data</v></c></row>'
    row = '<row><c r="A2" t="s"><v>1</v></c><c r="B2"><v>1234.5</v></c><c r="D2" s="1"><v>46000</v></c></row>'
    headers, rows = sheet.read("a.xlsx", xlsx(head + row, "<si><t>Nome</t></si><si><r><t>An</t></r><r><t>a</t></r></si>"))
    assert headers == ["Nome", "Valor", "", "Data"]
    assert rows == [["Ana", "1234,5", "", "09/12/2025"]]
    assert sheet.number("0.30000000000000004") == "0,3" and sheet.number("12345678901.0") == "12345678901"


@pytest.mark.parametrize("name, data", [
    ("a.xls", b"x"), ("a.xlsx", b"not a zip"), ("a.csv", b"Nome\n"), ("a.csv", b"n\n" + b"1\n" * (sheet.MAX_ROWS + 1)),
    ("a.xlsx", xlsx("", extra='<!DOCTYPE x [<!ENTITY a "b">]>')), ("a.csv", b"x" * (sheet.MAX_BYTES + 1)),
])
def test_a_file_it_cannot_use_says_why(name, data):
    with pytest.raises(sheet.SheetError):
        sheet.read(name, data)


def test_columns_are_matched_by_name_and_never_twice():
    got = sheet.match([NAME, SAVE, CITY, dict(NAME, title="CPF")], ["CIDADE", "Nome do cliente", "x"])
    assert [(c["step"], c["column"]) for c in got] == [(0, 1), (2, 0), (3, -1)]


def test_the_report_never_starts_a_formula():
    text = sheet.report(["Nome"], [["=cmd()"], ["-5,2"], ["Bia"]], [("ok", ""), ("failed", "parou")]).decode("utf-8-sig")
    assert text.splitlines()[1:] == ["2;'=cmd();feita;", "3;-5,2;não terminou;parou", "4;Bia;não começou;"]


def go(fd, columns=None, yes=True):  # noqa: F811
    fd.sheet_run(fd.sheet["id"], columns or {"0": 0}, "drive", None)
    (ident, writer), = fd.ask_writers.items()
    fd.ask_writers.clear()
    summary = fd.asks.pop(ident)["summary"]
    writer(core.frame_answer(ident, yes))
    end = time.time() + 5
    while fd.routine_running and time.time() < end:
        time.sleep(0.01)
    return summary


def test_each_line_runs_once_with_its_own_values(fd):  # noqa: F811
    fd.lessons = {"cadastro": {"steps": [NAME, CITY, SAVE], "approved": ""}}
    fd.sheet_load("cadastro", "clientes.csv", "Nome;Cidade\nBia;Osório\nCaio;Torres\n".encode())
    assert go(fd, yes=False) and not fd.sent
    summary = go(fd, {"0": 0, "1": 1})
    assert "Bia" in summary and "2 linhas" in summary
    assert [[s.get("value") for s in x["steps"]] for x in fd.sent] == [["Bia", "Osório", None], ["Caio", "Torres", None]]
    state = fd.lessons_state()["sheet"]
    assert (state["ok"], state["failed"], state["running"]) == (2, 0, False)
    with pytest.raises(core.RequestError):  # never the same line twice
        fd.sheet_run(fd.sheet["id"], {"0": 0}, "drive", None)
    json.dumps(state)


def test_it_stops_after_three_failures_and_on_esc_and_goes_on_from_there(fd):  # noqa: F811
    fd.lessons = {"cadastro": {"steps": [NAME, SAVE], "approved": ""}}
    fd.sheet_load("cadastro", "c.csv", b"Nome\n" + b"\n".join(b"n%d" % i for i in range(8)))
    ends = ["done", "error", "error", "error", "stopped", "done", "done", "done"]
    plain = fd.start_run

    def start(*a, **k):
        plain(*a, **k)
        fd.runs[-1] = type("R", (), {"status": ends[len(fd.runs) - 1], "detail": "parou", "title": ""})

    fd.start_run = start
    go(fd)
    assert len(fd.sheet["results"]) == 4 and "3 linhas seguidas" in fd.notes[-1]
    go(fd)
    assert len(fd.sheet["results"]) == 5
    go(fd)
    assert [r[0] for r in fd.sheet["results"]] == ["ok", *["failed"] * 4, "ok", "ok", "ok"]
    assert [x["steps"][0]["value"] for x in fd.sent] == [f"n{i}" for i in range(8)]


def test_a_routine_with_a_password_or_nothing_to_fill_is_refused(fd):  # noqa: F811
    for steps in ([NAME, PASSWORD, SAVE], [SAVE]):
        fd.lessons = {"x": {"steps": steps, "approved": ""}}
        with pytest.raises(core.RequestError):
            fd.sheet_load("x", "c.csv", b"Nome\nAna\n")
