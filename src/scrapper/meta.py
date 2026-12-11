# -*- coding: utf-8 -*-
"""Record scrape provenance in the meta table.

Replaces the legacy info table (dropped with the v4 schema): the tts
ingest reads scrape_year for logging, nothing else consumes it.
"""

from datetime import datetime, timezone

from database.Database import Database
from settings import CONFIG, YEAR
from utils.DateUtils import get_scrapper_year


def scrape_year():
    year = CONFIG.get(YEAR)
    return int(year) if year else get_scrapper_year()


def write_meta():
    print("Saving scrape metadata...")
    db = Database()
    db.insert('meta', {'key': 'scrape_year', 'value': str(scrape_year())})
    db.insert('meta', {'key': 'scraped_at',
                       'value': datetime.now(timezone.utc).isoformat()})
    db.insert('meta', {'key': 'schema_version', 'value': '4'})
    db.connection.close()


if __name__ == '__main__':
    write_meta()
