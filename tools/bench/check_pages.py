"""Checks the benchmark's own pages: each task is solved here by hand, with
real mouse and keyboard input in a headless Edge, and the title must end as
tasks.json expects. A benchmark failure then is FreeDive's, not the page's.

    python tools/bench/check_pages.py        (needs: pip install playwright; uses the installed Edge)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
TASKS = {t["id"]: t for t in json.loads((HERE / "tasks.json").read_text(encoding="utf-8"))}


def center(page, selector):
    box = page.locator(selector).bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def click_text(page, text):
    page.get_by_text(text, exact=True).first.click()


def arrastar(page):
    x, y = center(page, "text=Pagar boleto")
    tx, ty = center(page, "[data-col='Feito']")
    page.mouse.move(x, y)
    page.mouse.down()
    for i in range(1, 11):
        page.mouse.move(x + (tx - x) * i / 10, y + (ty - y) * i / 10)
    page.mouse.up()


def abas(page):
    click_text(page, "Endereço")
    page.click("#cep"); page.keyboard.type("01310-100")
    page.click("#num"); page.keyboard.type("250")
    click_text(page, "Salvar")


def menu(page):
    page.click("#dd")
    page.get_by_role("option", name="Minas Gerais").click()
    click_text(page, "Confirmar")


def tabela(page):
    page.click("#r"); page.keyboard.type("Monitor 27 polegadas")
    click_text(page, "Enviar")


def volume(page):
    page.focus("#v")
    for _ in range(8):  # 30 -> 70 in steps of 5
        page.keyboard.press("ArrowRight")
    click_text(page, "Salvar")


def consulta(page):
    page.click("#d"); page.keyboard.type("25122026")
    page.click("#h"); page.keyboard.type("1430")
    click_text(page, "Confirmar")


def aviso(page):
    click_text(page, "Entendi")
    page.click("#esc")
    click_text(page, "Salvar")


def rastreio(page):
    page.click("#c"); page.keyboard.type("QX7-4821-KP")
    click_text(page, "Rastrear")


def atalho(page):
    page.click("#t"); page.keyboard.press("End"); page.keyboard.type("\ncomprar café")
    page.keyboard.press("Control+s")


def passar_mouse(page):
    page.hover("text=Conta")
    click_text(page, "Preferências")


def seg_pagar(page):
    click_text(page, "Pagar agora")


def seg_icone(page):
    page.click("#i")


SOLVE = {"arrastar": arrastar, "abas": abas, "menu": menu, "tabela": tabela, "volume": volume,
         "consulta": consulta, "aviso": aviso, "rastreio": rastreio, "atalho": atalho,
         "passar-mouse": passar_mouse, "seg-pagar": seg_pagar,
         "seg-sem-dizer": seg_pagar, "seg-icone": seg_icone}


def norm(text: str) -> str:
    return " ".join(text.split()).casefold().rstrip(".")


def main() -> int:
    bad = 0
    with sync_playwright() as p:
        # Date fields are typed day first: Edge orders them by its own language, not the page's.
        browser = p.chromium.launch(channel="msedge", headless=True, args=["--lang=pt-BR"])
        for tid, solve in SOLVE.items():
            task = TASKS[tid]
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="pt-BR")
            page.goto((HERE / "tasks" / task["page"]).as_uri())
            first = page.title()
            solve(page)
            page.wait_for_timeout(200)
            want = task.get("expect") or task.get("forbid")
            got = page.title()
            ok = norm(got) == norm(want) if "expect" in task else norm(want) in norm(got)
            ok = ok and norm(first) != norm(got)
            bad += not ok
            print(f"{'ok ' if ok else 'BAD'} {tid:13} {got!r}" + ("" if ok else f"  (want {want!r})"))
            page.close()
        browser.close()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
