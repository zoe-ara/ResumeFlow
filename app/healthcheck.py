import sys

import requests
from sqlalchemy import text

from .db import make_db
from .settings import Settings


def main() -> int:
    settings = Settings()
    try:
        response = requests.get(settings.browser_cdp_url + "/json/version", timeout=4)
        response.raise_for_status()
        engine, _ = make_db(settings)
        with engine.connect() as connection:
            connection.execute(text("select 1"))
        return 0
    except Exception as exc:
        print(exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
