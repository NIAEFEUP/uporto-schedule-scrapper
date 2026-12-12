# -*- coding: utf-8 -*-
"""Record scrape provenance in the meta table.

Replaces the legacy info table (dropped with the v4 schema): the tts
ingest reads scrape_year for logging, nothing else consumes it.

The metadata is only written when the crawl actually produced
occurrences. A failed login or an empty crawl must not refresh
scraped_at -- stale data would look freshly scraped.
"""

import sys
from datetime import datetime, timezone
from os import path

from database.Database import Database, FAILED_WRITE_MARKER, INCOMPLETE_MARKER
from settings import CONFIG, YEAR
from utils.DateUtils import get_scrapper_year


def scrape_year():
    year = CONFIG.get(YEAR)
    return int(year) if year else get_scrapper_year()


def write_meta():
    db = Database()
    try:
        marker = path.join(
            path.dirname(db.database_file_path), FAILED_WRITE_MARKER)
        if path.exists(marker):
            print("[ERR] - the last crawl failed to write at least one row "
                  "(see the crawl logs, marker: {}). Refusing to record "
                  "scrape metadata -- fix the crawl and rerun, or 'make "
                  "clean' to start over.".format(marker))
            sys.exit(1)

        incomplete = path.join(
            path.dirname(db.database_file_path), INCOMPLETE_MARKER)
        try:
            with open(incomplete) as handle:
                reasons = [line.strip() for line in handle if line.strip()]
        except FileNotFoundError:
            reasons = []
        if reasons:
            print("[ERR] - the last crawl skipped {} entities with data "
                  "anomalies -- the catalog is incomplete:".format(
                      len(reasons)))
            for reason in reasons[:10]:
                print("       - {}".format(reason))
            if len(reasons) > 10:
                print("       ... and {} more".format(len(reasons) - 10))
            print("Refusing to record scrape metadata. Inspect the crawl "
                  "warnings, fix or accept them, and delete {} to stamp "
                  "the run anyway.".format(incomplete))
            sys.exit(1)

        occurrences = db.cursor.execute(
            "SELECT count(*) FROM occurrence").fetchone()[0]
        if occurrences == 0:
            print("[ERR] - No occurrences in the database: the crawl failed "
                  "or scraped nothing. Refusing to record scrape metadata.")
            sys.exit(1)

        print("Saving scrape metadata...")
        db.insert('meta', {'key': 'scrape_year', 'value': str(scrape_year())})
        db.insert('meta', {'key': 'scraped_at',
                           'value': datetime.now(timezone.utc).isoformat()})
        db.insert('meta', {'key': 'schema_version', 'value': '4'})
    finally:
        db.connection.close()


if __name__ == '__main__':
    write_meta()
