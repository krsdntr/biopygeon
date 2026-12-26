"""CLI commands for optional polite-pool email and Semantic Scholar API key configuration."""

from __future__ import annotations

from typing import Optional

import typer
from rich.console import Console

from biopygeon.config import get_config_path, load_config, save_config

app = typer.Typer(help="Configure optional polite-pool email and API keys.")
console = Console()


@app.command("set")
def auth_set(
    email: Optional[str] = typer.Option(None, "--email", help="Academic email for OpenAlex/NCBI polite pool."),
    s2_key: Optional[str] = typer.Option(None, "--s2-key", help="Optional Semantic Scholar API key."),
) -> None:
    """Save optional configuration locally."""
    if email is None and s2_key is None:
        console.print("[yellow]Provide --email and/or --s2-key.[/yellow]")
        raise typer.Exit(code=1)
    save_config(email=email, s2_key=s2_key)
    console.print(f"[green]Saved configuration to[/green] {get_config_path()}")


@app.command("status")
def auth_status() -> None:
    """Show current local configuration status."""
    cfg = load_config()
    console.print(f"Config file : {get_config_path()}")
    console.print(f"Email       : {cfg.get('email') or '(not set — optional)'}")
    console.print(f"S2 API Key  : {'(set)' if cfg.get('s2_key') else '(not set — optional)'}")
