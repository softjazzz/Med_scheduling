# ruff: noqa: E501  (inline XML fixture strings)
"""Create synthetic fixtures for tools/m0/test/e2e.cjs (fictional names only).

Usage: python tools/m0/test/make_fixtures.py <out-dir>
"""

import sys
import zipfile
from pathlib import Path

NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def col(c: int) -> str:
    out, c = "", c + 1
    while c:
        c, rem = divmod(c - 1, 26)
        out = chr(65 + rem) + out
    return out


def roster_rows() -> list[list[str]]:
    names = ["张晓梅", "李娜", "王芳芳", "刘洋", "陈静", "赵敏"]
    codes = ["A", "P", "N", "夜下", "休", "A", "A"]
    rows = [["姓名", "工号", "手机", "层级"] + [f"D{d}" for d in range(7)] + ["备注"]]
    for i, n in enumerate(names):
        row = [n, f"10{i:02d}", f"1380013{i:04d}", f"N{i % 4 + 1}"]
        row += [codes[(i + d) % 7] for d in range(7)]
        row.append("与李娜换班" if i == 0 else ("孕期，不排夜班" if i == 2 else ""))
        rows.append(row)
    return rows


def write_xlsx(path: Path) -> None:
    shared: list[str] = []
    index: dict[str, int] = {}

    def s(v: str) -> int:
        if v not in index:
            index[v] = len(shared)
            shared.append(v)
        return index[v]

    sheet_rows = []
    for ri, row in enumerate(roster_rows()):
        cells = []
        for ci, v in enumerate(row):
            ref = f"{col(ci)}{ri + 1}"
            if ri == 0 and 4 <= ci <= 10:  # Excel date serials, 46328 = 2026-11-02
                cells.append(f'<c r="{ref}"><v>{46328 + ci - 4}</v></c>')
            elif v:
                cells.append(f'<c r="{ref}" t="s"><v>{s(v)}</v></c>')
        sheet_rows.append(f'<row r="{ri + 1}">{"".join(cells)}</row>')
    head = '<?xml version="1.0" encoding="UTF-8"?>'
    files = {
        "[Content_Types].xml": head
        + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/></Types>',
        "_rels/.rels": head
        + f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": head
        + f'<workbook {NS} xmlns:r="{REL}"><sheets><sheet name="11月班表" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": head
        + f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/sharedStrings.xml": head
        + f"<sst {NS}>"
        + "".join(f"<si><t>{v}</t></si>" for v in shared)
        + "</sst>",
        "xl/worksheets/sheet1.xml": head
        + f"<worksheet {NS}><sheetData>{''.join(sheet_rows)}</sheetData></worksheet>",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)


def write_gbk_csv(path: Path) -> None:
    rows = [
        ["姓名", "层级", "D1", "D2", "备注"],
        ["孙丽", "N2", "A", "P", "联系 13912345678"],
        ["周强", "N3", "N", "夜下", ""],
    ]
    path.write_bytes("\r\n".join(",".join(r) for r in rows).encode("gbk"))


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    write_xlsx(out / "test_roster.xlsx")
    write_gbk_csv(out / "gbk.csv")
    print(f"fixtures written to {out}")
