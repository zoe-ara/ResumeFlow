"""Supervised entrypoint for the synchronous JobVision collector."""
from __future__ import annotations
import logging
import time
from .collector import Collector
from .db import make_db
from .settings import Settings
from .e_estekhdam import run_once as run_e_estekhdam_once
from .divar_chat import run_once as run_divar_chat_once
from .zobin_dispatch_loop import start_dispatch_thread

def main() -> None:
    settings = Settings()
    logging.basicConfig(level=getattr(logging, settings.log_level, logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    engine, session_factory = make_db(settings)
    collector = Collector(settings, session_factory)
    start_dispatch_thread(session_factory)
    while True:
        try:
            collector.run_once()
        except Exception:
            logging.getLogger(__name__).exception("collector run failed")
        try:
            run_e_estekhdam_once(session_factory)
        except Exception:
            logging.getLogger(__name__).exception("e_estekhdam run failed")
        try:
            run_divar_chat_once(session_factory)
        except Exception:
            logging.getLogger(__name__).exception("divar_chat run failed")
        time.sleep(settings.poll_interval)

if __name__ == "__main__":
    main()
