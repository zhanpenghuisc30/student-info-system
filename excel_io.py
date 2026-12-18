from datetime import datetime
from io import BytesIO
import sqlite3
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from flask import Blueprint, render_template, request, send_file
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException

from auth import require_role
from db import get_db, record_event
from students import FIELDS, STUDENT_SELECT, validate_student

excel = Blueprint("excel", __name__, url_prefix="/excel")
HEADERS = ("学号", "姓名", "性别", "出生日期", "联系电话", "电子邮箱", "入学日期", "班级编号")
MAX_ROWS = 500
MAX_BYTES = 3 * 1024 * 1024
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def workbook_response(name, rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "学生档案"
    sheet.freeze_panes = "A2"
    for row_number, row in enumerate([HEADERS, *rows], 1):
        for col, value in enumerate(row, 1):
            cell = sheet.cell(row_number, col)
            cell.value = "" if value is None else str(value)
            cell.data_type = "s"
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="13675B")
        cell.alignment = Alignment(vertical="center")
    for column in "ABCDEFGH":
        sheet.column_dimensions[column].width = 22
    sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    book.save(output)
    output.seek(0)
    response = send_file(output, download_name=name, as_attachment=True, mimetype=MIME, max_age=0)
    response.headers["Cache-Control"] = "no-store"
    return response


@excel.get("/template")
@require_role("admin")
def template():
    return workbook_response("学生档案导入模板.xlsx", [])


@excel.get("/export")
@require_role("admin")
def export():
    db = get_db()
    status = request.args.get("status", "active")
    if status not in {"active", "inactive", "all"}:
        status = "active"
    records = db.execute(
        STUDENT_SELECT + " WHERE (?='all' OR s.active=?) ORDER BY s.student_no",
        (status, int(status == "active")),
    ).fetchall()
    rows = [
        tuple(row[key] for key in (*FIELDS[:-1], "class_no")) for row in records
    ]
    response = workbook_response("学生档案导出.xlsx", rows)
    with db:
        record_event(db, "导出学生", f"{status}/{len(records)}")
    return response


def read_excel(upload):
    if not upload or not upload.filename.lower().endswith(".xlsx"):
        raise ValueError("请上传 .xlsx 文件。")
    raw = upload.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("文件大小不能超过 3 MB。")
    try:
        with ZipFile(BytesIO(raw)) as compressed:
            files = compressed.infolist()
            if len(files) > 200 or sum(f.file_size for f in files) > 12 * 1024 * 1024:
                raise ValueError("工作簿解包后过大，请拆分为多个文件。")
        book = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            sheet = book.active
            if sheet.max_column is None or sheet.max_row is None or sheet.max_column != len(HEADERS):
                raise ValueError("表头应包含模板中的 8 列，请使用导入模板。")
            if sheet.max_row > MAX_ROWS + 1:
                raise ValueError(f"每次最多处理 {MAX_ROWS} 行数据，请拆分文件。")
            rows = iter(sheet.iter_rows(min_row=1, max_row=sheet.max_row, max_col=len(HEADERS)))
            first = next(rows, ())
            if tuple(cell.value for cell in first) != HEADERS:
                raise ValueError("表头名称或顺序不匹配，请使用导入模板。")
            yield from (
                (n, [cell.value for cell in cells], any(cell.data_type == "f" for cell in cells))
                for n, cells in enumerate(rows, 2) if any(cell.value is not None for cell in cells)
            )
        finally:
            book.close()
    except (BadZipFile, InvalidFileException, ParseError, KeyError, OSError, TypeError, AttributeError, IndexError) as error:
        raise ValueError("无法读取工作簿，请使用有效的 .xlsx 文件。") from error


def cell_text(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


@excel.route("/", methods=["GET", "POST"])
@require_role("admin")
def index():
    if request.method == "GET":
        return render_template("excel.html")
    try:
        rows = list(read_excel(request.files.get("workbook")))
        if not rows:
            raise ValueError("工作簿中没有可导入的数据行。")
    except ValueError as error:
        return render_template("excel.html", file_error=str(error)), 400
    db = get_db()
    success, failures = 0, []
    with db:
        db.execute("BEGIN IMMEDIATE")
        classes = dict(db.execute("SELECT class_no, id FROM classrooms WHERE active=1"))
        for number, cells, has_formula in rows:
            if has_formula:
                failures.append((number, "请先把公式转换成普通值。"))
                continue
            values = dict(zip(FIELDS, map(cell_text, cells), strict=True))
            if not values["gender"]:
                values["gender"] = "未填写"
            values["class_id"] = str(classes.get(values["class_id"], ""))
            errors = validate_student(values, None)
            if errors:
                failures.append((number, " ".join(errors)))
                continue
            try:
                db.execute(
                    "INSERT INTO students (student_no, name, gender, birthday, phone, email, enrolled_on, class_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    tuple((values[key] or None) if key == "birthday" else values[key] for key in FIELDS),
                )
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                    raise
                failures.append((number, "学号已存在，本行未覆盖已有档案。"))
                continue
            success += 1
        record_event(db, "导入学生", f"成功 {success}，失败 {len(failures)}")
    return render_template("excel.html", success=success, failures=failures)

