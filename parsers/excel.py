from openpyxl import Workbook
from openpyxl.utils import get_column_letter


def build_xlsx(path: str, headers: list, rows: list, file_label: str) -> str:
    wb = Workbook()
    ws = wb.active
    ws.title = "data"
    ws.append(list(headers) + ["label"])
    for row in rows:
        ws.append(list(row) + [file_label])
    label_col = len(headers) + 1
    ws.column_dimensions[get_column_letter(label_col)].hidden = True
    ws.freeze_panes = "A2"
    for idx, header in enumerate(headers, start=1):
        width = max(len(str(header)), 12) + 4
        ws.column_dimensions[get_column_letter(idx)].width = min(width, 60)
    wb.save(path)
    return path
