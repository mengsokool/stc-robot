"""Entry point: python -m stc_robot --config config.toml"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
from pathlib import Path

import uvicorn

from .app import create_app
from .config import load_config
from .local_state import LocalState


def main() -> None:
    parser = argparse.ArgumentParser(description="STC Link PR robot daemon")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx logs every request at INFO; the manifest poll and heartbeat would flood the journal.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    config = load_config(args.config)
    # The journal on the Pi is lost at every reboot: keep our own log too, for bug reports.
    log_dir = config.base_dir / "logs"
    log_dir.mkdir(exist_ok=True)
    file_log = logging.handlers.TimedRotatingFileHandler(log_dir / "daemon.log", when="midnight", backupCount=14,
                                                         encoding="utf-8")
    file_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(file_log)
    # Screen-side settings live next to config.toml (mode, PIN, paired token...).
    local = LocalState.load(config.base_dir / "robot-local.json")
    if not (config.base_dir / "robot-local.json").exists():
        local.mode = config.roam.mode
    logging.getLogger(__name__).info(
        "media=%s ui=%s camera=%s stc_link=%s",
        config.media.dir, config.ui_dir, config.presence.camera, config.stc_link.base_url,
    )
    uvicorn.run(create_app(config, local), host=config.server.host, port=config.server.port, log_level="info")


if __name__ == "__main__":
    main()
