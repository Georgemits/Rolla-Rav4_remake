"""mikethefreak telemetry node: samples the Corolla's ECU over an ELM327 and uploads to the server."""
from pathlib import Path


def _version() -> str:
    for d in [Path(__file__).resolve().parent, *Path(__file__).resolve().parents[:3]]:
        if (d / "VERSION").is_file():
            return (d / "VERSION").read_text().strip()
    return "0.0.0"


__version__ = _version()
