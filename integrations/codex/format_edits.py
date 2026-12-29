"""Optional host-side formatting for complete Rust edits, before the host applies them."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


def format_edits(files, *, rustfmt):
    """Return a fresh mapping. Use a trusted absolute toolchain executable, not a rustup proxy."""
    binary = Path(rustfmt)
    if not binary.is_absolute() or not binary.is_file():
        raise ValueError("Expected an absolute rustfmt executable path")
    result = dict(files)
    with TemporaryDirectory() as work:
        # An explicit empty config prevents discovery of parent and user settings.
        config = Path(work, "rustfmt.toml")
        config.touch()
        for path, source in files.items():
            if not path.endswith(".rs"):
                continue
            newline = "Windows" if source.partition("\n")[0].endswith("\r") else "Unix"
            command = [binary, "--edition", "2024", "--style-edition", "2024",
                       "--config-path", config, "--config", f"skip_children=true,newline_style={newline}",
                       "--emit", "stdout"]
            try:
                run = subprocess.run(command, input=source.encode("utf-8"), cwd=work, env={},
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10)
                result[path] = run.stdout.decode("utf-8")
            except (OSError, subprocess.SubprocessError, UnicodeError):
                raise ValueError("Could not format Rust edits") from None
            if source.strip() and not result[path].strip():
                raise ValueError("Empty rustfmt output")
    return result
