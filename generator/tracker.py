"""Append one application to the Excel tracker (Data/Applied_Jobs.xlsx).

Expected header row: Job | Link | Submitted | Response | Response Date
Columns are found by header name, so their order can change.
"""

import datetime as dt
import shutil
from pathlib import Path

import openpyxl


class TrackerError(Exception):
    pass


def _check_not_open(path: Path):
    lock = path.with_name("~$" + path.name)
    if lock.exists():
        raise TrackerError(f"{path.name} looks open in Excel. Close it and run again.")
    try:
        with open(path, "r+b"):
            pass
    except PermissionError:
        raise TrackerError(f"{path.name} is locked (open in Excel?). Close it and run again.")


def _columns(ws):
    cols = {}
    for cell in ws[1]:
        if cell.value:
            cols[str(cell.value).strip().lower()] = cell.column
    for need in ("job", "link"):
        if need not in cols:
            raise TrackerError(f"Tracker header has no '{need.title()}' column.")
    return cols


def add_application(path, job, link="", submitted=None, dry_run=False):
    """Add a row. Returns (row_number, message). Skips if the link is already listed."""
    path = Path(path)
    if not path.exists():
        raise TrackerError(f"Tracker not found: {path}")
    _check_not_open(path)

    wb = openpyxl.load_workbook(path)
    ws = wb.worksheets[0]
    cols = _columns(ws)
    job_col, link_col = cols["job"], cols["link"]

    # The application list is the block of rows under the header, ending at the first
    # empty row. Anything further down (such as a "Follow Ups" list) is left alone.
    last = 1
    for r in range(2, ws.max_row + 2):
        val = ws.cell(r, job_col).value
        if val in (None, ""):
            break
        last = r
        same_job = str(val).strip().lower() == job.strip().lower()
        same_link = link and str(ws.cell(r, link_col).value or "").strip() == link.strip()
        if same_job and (same_link or not link):
            return r, f"Already in the tracker (row {r}); nothing added."

    row = last + 1
    if any(ws.cell(row, c).value not in (None, "") for c in range(1, ws.max_column + 1)):
        ws.insert_rows(row)  # no empty row before the next block: make room
    ws.cell(row, job_col, job)
    if link:
        ws.cell(row, link_col, link)
    if "submitted" in cols:
        when = submitted or dt.date.today()
        c = ws.cell(row, cols["submitted"], dt.datetime(when.year, when.month, when.day))
        # Match the date format of the latest row that has a real date.
        c.number_format = "m/d/yyyy"
        for r in range(last, 1, -1):
            prev = ws.cell(r, cols["submitted"])
            if isinstance(prev.value, dt.datetime):
                if prev.number_format != "General":
                    c.number_format = prev.number_format
                break

    if dry_run:
        return row, f"Dry run: would add row {row}."
    shutil.copy2(path, path.with_suffix(".xlsx.bak"))
    wb.save(path)
    return row, f"Added row {row} (backup saved as {path.name}.bak)."
