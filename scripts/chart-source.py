"""Add a provenance line and legible columns to each generated chart workbook before validation."""

import io
import json
import posixpath
import sys
from zipfile import ZipFile
from xml.etree import ElementTree as ET
from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

source, output, notes, font = sys.argv[1:]
mapping = json.loads(notes)
prepared = {}
with ZipFile(source) as origin, ZipFile(output, "x") as written:
    for part, note in mapping.items():
        directory, name = posixpath.split(part)
        items = ET.fromstring(origin.read(f"{directory}/_rels/{name}.rels"))
        targets = [s.get("Target") for s in items if s.get("Target", "").endswith(".xlsx")]
        if len(targets) != 1:
            raise ValueError("Need one generated chart workbook")
        target = posixpath.normpath(posixpath.join(directory, targets[0])).lstrip("/")
        book = load_workbook(io.BytesIO(origin.read(target)))
        sheet = book.active
        original_rows = sheet.max_row
        for col in range(1, sheet.max_column + 1):
            sheet.column_dimensions[get_column_letter(col)].width = 26
            if sheet.cell(1, col).value is None:
                sheet.cell(1, col).value = "Task group"
        last = sheet.max_column
        sheet.merge_cells(
            start_row=original_rows + 2, start_column=1, end_row=original_rows + 2, end_column=last
        )
        sheet.cell(original_rows + 2, 1).value = "Source — " + note
        sheet.row_dimensions[original_rows + 2].height = 54
        sheet.cell(original_rows + 2, 1).alignment = Alignment(wrap_text=True, vertical="center")
        for row in sheet:
            for cell in row:
                if cell.value is not None:
                    cell.font = Font(
                        name=font, size=11, bold=cell.row == 1, italic=cell.row > original_rows
                    )
        stream = io.BytesIO()
        book.save(stream)
        prepared[target] = stream.getvalue()
    for info in origin.infolist():
        written.writestr(
            info, prepared[info.filename] if info.filename in prepared else origin.read(info)
        )
