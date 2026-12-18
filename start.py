import argparse
from werkzeug.security import generate_password_hash
import webbrowser
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from werkzeug.serving import make_server

from app import create_app
from backup import backup_if_due
from db import seed_demo
from academic_seed import seed_academics

DEMO_ADMIN_USERNAME = "demo_admin"
DEMO_ADMIN_PASSWORD_HASH = generate_password_hash("SchoolDemo2026!")

def main():
    parser = argparse.ArgumentParser(description="Start the local student information system.")
    parser.add_argument("--port", type=int, help="Local TCP port (5000 normally, 5042 for practice).")
    parser.add_argument("--open-browser", action="store_true", help="Open the local system in your browser.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--database", type=Path, help="Open an existing restored database for verification.")
    mode.add_argument("--practice", action="store_true", help="Start with a fresh temporary demo database.")
    args = parser.parse_args()
    port = args.port if args.port is not None else (5042 if args.practice else 5000)
    if not 1 <= port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.database is not None and not args.database.is_file():
        parser.error("--database must point to an existing database file")
    location = TemporaryDirectory(prefix="student-practice-") if args.practice else nullcontext()
    with location as practice_dir:
        config = None
        if practice_dir is not None:
            config = {
                "DATABASE": Path(practice_dir) / "demo.sqlite3",
                "PRACTICE_MODE": True,
                "SESSION_COOKIE_NAME": "student_practice_session",
            }
        elif args.database is not None:
            config = {"DATABASE": args.database.resolve()}
        app = create_app(config)
        if args.database is None:
            with app.app_context():
                seed_demo(admin_username=DEMO_ADMIN_USERNAME, admin_password_hash=DEMO_ADMIN_PASSWORD_HASH)
                seed_academics()
                if not args.practice:
                    backup_if_due(app.config["DATABASE"])
        if args.open_browser:
            browser_port = args.port if args.port is not None else 0
            server = make_server("127.0.0.1", browser_port, app, threaded=True)
            with server:
                url = f"http://127.0.0.1:{server.server_port}"
                print(f"Open {url} in your browser. Keep this window open.", flush=True)
                webbrowser.open(url)
                server.serve_forever()
        else:
            print(f"Open http://127.0.0.1:{port} in your browser. Press Ctrl+C to stop.", flush=True)
            app.run(host="127.0.0.1", port=port)



if __name__ == "__main__":
    main()


