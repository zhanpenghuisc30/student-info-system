import os
import secrets
import sqlite3
from pathlib import Path

from flask import Flask, g, render_template
from db import init_app
from auth import auth
from students import students
from classrooms import classrooms
from audit import audit_pages
from catalog import catalog
from excel_io import excel
from grades import grades
from reports import statistics
from grade_batches import batches
from dashboard import dashboard


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SMS_SECRET_KEY") or secrets.token_hex(32),
        DATABASE=Path(app.instance_path) / "school.sqlite3",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=3_250_000,
    )
    if config:
        app.config.update(config)
    init_app(app)
    for blueprint in (auth, students, classrooms, catalog, grades, statistics, excel, audit_pages, batches, dashboard):
        app.register_blueprint(blueprint)

    @app.after_request
    def sensitive_pages(response):
        if getattr(g, "user", None) is not None:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(sqlite3.OperationalError)
    def database_unavailable(error):
        app.logger.warning("SQLite operation failed (%s)", getattr(error, "sqlite_errorname", "OperationalError"))
        return render_template(
            "error.html", code=503, message="数据库暂时无法处理请求。本次操作未完成，请稍后重试。",
        ), 503

    @app.errorhandler(400)
    @app.errorhandler(413)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(500)
    def error_page(error):
        messages = {
            400: "请求已失效，请返回后刷新页面并重试。",
            403: "当前账号无权访问此内容或执行这项操作。",
            404: "找不到请求的记录或页面。",
            413: "上传文件过大，Excel 文件不能超过 3 MB。",
            500: "操作未完成，请稍后重试。",
        }
        return render_template("error.html", code=error.code, message=messages[error.code]), error.code

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000)

