"""Desktop EXE launcher for Biopygeon v2.0 (PyInstaller + Inno Setup)."""

from biopygeon.server import launch_desktop_app


def main() -> None:
    launch_desktop_app(port=0, open_browser=True, auto_exit=True, idle_timeout_s=180)


if __name__ == "__main__":
    main()
