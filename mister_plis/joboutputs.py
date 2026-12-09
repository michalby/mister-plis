"""A job's result: what a tool returned, turned into the outputs a result page shows (JSON), its files named and
written into the job folder (:func:`render_outputs`). Split from mister_plis/jobs.py, which still offers these names."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .outputs import Table as TableOutput
from .outputs import coerce_outputs
from .toolkit import safe_filename

if TYPE_CHECKING:
    from .jobs import Job

# Excel's limits: a table beyond them is kept as .csv instead
XLSX_ROWS, XLSX_COLS = 1_048_576, 16_384


def _json_safe(v: Any) -> Any:
    """NaN / ±inf are not valid JSON — turn them into null so one odd number can't break a result page."""
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    if isinstance(v, dict):
        return {k: _json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_json_safe(x) for x in v]
    return v




def render_outputs(job: Job, result: Any) -> list[dict]:
    """A tool's result → the job's outputs (JSON), its files named and written into the job folder. Runs where the
    files are: in the server's process, or in a job's own process (mister_plis/jobproc.py)."""
    ctx = job.ctx
    assert ctx is not None
    used: set[Path] = set()
    renamed: dict[Path, Path] = {}
    work = job.workdir.resolve()

    def free(folder: Path, name: str) -> Path:
        """``folder/name`` with the date / name / keyword prefix, numbered if it is taken."""
        base = Path(job.file_name(name))
        p, n = folder / base, 2
        while p.exists() or p in used:
            p = folder / f"{base.stem}-{n}{base.suffix}"
            n += 1
        used.add(p)
        return p

    def save(name: str, data: bytes) -> Path:
        p = free(ctx.outdir, name)
        p.write_bytes(data)
        return p

    def place(path: Path) -> Path:
        """Give a result file its "<date>_<who>_<keyword>_<name>" name (an upload is copied in)."""
        path = Path(path).resolve()
        if path not in renamed:
            if work not in path.parents:
                dest = free(ctx.outdir.resolve(), path.name)
                shutil.copy2(path, dest)
            elif path.name != job.file_name(path.name):
                dest = free(path.parent, path.name)
                path.rename(dest)
            else:
                dest = path
            renamed[path] = dest
        return renamed[path]

    def url_for(path: Path) -> str:
        rel = place(path).relative_to(work).as_posix()
        return f"/api/jobs/{job.id}/files/{rel}"

    outputs = coerce_outputs(result)
    for o in outputs:  # rename before rendering: File / Image / Video read the file's name and size
        if isinstance(getattr(o, "src", None), (str, Path)):
            o.src = place(o.src)
    # every file offered for download is named this way; files inside zips keep their names
    rendered = []
    for i, o in enumerate(outputs):
        d = _json_safe(o.render(url_for, save))
        if job.record and isinstance(o, TableOutput):
            d["file"] = _keep_table(o, job.workdir, i)  # the whole table, whatever the page shows
            if isinstance(d.get("download"), dict):
                d["download"]["derived"] = "table"  # the same data again, as the tool offers it
        rendered.append(d)
    return rendered


def _keep_table(o: TableOutput, workdir: Path, index: int) -> str:
    """Write a result table in full to ``tables/NN_<title>.xlsx`` — or ``.csv`` when it doesn't fit Excel's limits
    (never both). Returns the path inside the job folder."""
    import pandas as pd

    from .excel import csv_safe, long_text, write_table_workbook as write_workbook
    from .jobs import name_part

    df = o.df if isinstance(o.df, pd.DataFrame) else pd.DataFrame(o.df)
    shown = df.reset_index() if o.index else df
    title = str(o.title or "Table")
    folder = workdir / "tables"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{index + 1:02d}_{name_part(safe_filename(title))[:80] or 'Table'}"
    too_big = len(shown) + 1 > XLSX_ROWS or len(shown.columns) > XLSX_COLS or long_text(shown)
    if too_big:
        path = folder / f"{stem}.csv"
        csv_safe(shown).to_csv(path, index=False)
    else:
        path = folder / f"{stem}.xlsx"
        write_workbook(path, {title[:31] or "Table": shown})
    return path.relative_to(workdir).as_posix()
