# 学生信息管理系统

软件工程小组课程项目。使用 Flask、Jinja 和 SQLite 管理学生档案、班级和成绩，支持 Excel 导入导出。此版本仅供本机演示，使用虚构数据。

## 快速开始

安装 Python 3.13，解压后在包含 start.py 的目录打开 Windows PowerShell，依次运行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe start.py --practice --open-browser
```

浏览器会自动打开。使用期间保持终端开启，按 Ctrl+C 退出。练习模式退出后丢弃修改。需要保留数据时，运行以下命令并访问 http://127.0.0.1:5000 。

```powershell
.\.venv\Scripts\python.exe start.py
```

## 体验流程

三个本地演示账号的密码均为 `SchoolDemo2026!`。请勿使用真实学生信息或将演示服务直接暴露到公网。

| 角色 | 账号 | 可以尝试 |
| --- | --- | --- |
| 管理员 | demo_admin | 在学生档案中选择转班，比较两班人数、历史成绩和待录课程，取消预览后核对原班级 |
| 教师 | teacher | 在授权范围内预览批量成绩，再确认保存 |
| 学生 | student | 查看个人成绩 |

转班确认时会再次核对档案版本和相关数据，避免旧页面覆盖新的修改。

## 代码导航

- app.py、auth.py 负责应用初始化和身份验证。
- students.py、classrooms.py、transfer_review.py 负责档案、班级和转班预览。
- grades.py、grade_batches.py、reports.py 负责成绩和统计。
- excel_io.py、audit.py、backup.py 负责表格交换、日志和备份。
- templates 和 static 保存页面模板与样式。

## 运行测试

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

