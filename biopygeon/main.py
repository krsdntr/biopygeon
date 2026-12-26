"""Biopygeon v2.0 CLI entrypoint."""

from __future__ import annotations

import typer
from rich.console import Console

from biopygeon import __version__
from biopygeon.commands import auth, lit, target
from biopygeon.server import launch_desktop_app

app = typer.Typer(
    help=f"Biopygeon v{__version__}: Reproducible Literature, Bibliometrics & Protein Target Workbench.",
    no_args_is_help=True,
)
console = Console()

app.add_typer(lit.app, name="lit")
app.add_typer(target.app, name="target")
app.add_typer(auth.app, name="auth")


@app.command("app")
def launch_app(
    port: int = typer.Option(0, "--port", help="Local port (0 = auto-select free port)."),
    no_browser: bool = typer.Option(False, "--no-browser", help="Start server without opening a browser window."),
    auto_exit: bool = typer.Option(False, "--auto-exit", help="Auto-shutdown after idle heartbeat timeout."),
) -> None:
    """Launch the integrated HTML dashboard in a standalone Chrome/Edge app window."""
    launch_desktop_app(port=port, open_browser=not no_browser, auto_exit=auto_exit)


@app.command("version")
def show_version() -> None:
    """Print Biopygeon version."""
    console.print(f"Biopygeon v{__version__}")


if __name__ == "__main__":
    app()
