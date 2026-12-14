import os
import sqlite3
from datetime import datetime, timezone
from os.path import exists
from configparser import ConfigParser, ExtendedInterpolation


# Marker file left next to database.db when a write fails mid-crawl.
# `scrapy crawl` exits 0 even when the crawl is stopped, so this file is
# the only cross-process signal: meta.py refuses to stamp a run whose
# marker exists, and `make clean` removes it together with the database.
FAILED_WRITE_MARKER = '.write_failed'

# Marker file appended to whenever a data anomaly keeps an entity out of
# the dump (an unresolvable course page, an occurrence page without a
# stable id, a missing acronym or study-cycle row). The crawl can be
# otherwise healthy, but the catalog is silently incomplete, so meta.py
# refuses to stamp the run until the operator inspects and clears it.
INCOMPLETE_MARKER = '.incomplete'


# The v4 catalog schema: a database file missing any of these tables is a
# legacy dump (or something else entirely) and must not be reused.
REQUIRED_TABLES = ('faculty', 'course', 'faculty_course', 'course_unit',
                   'occurrence', 'meta')


class Database:
    # -------------------------------------------------------------------------
    # Creation
    # -------------------------------------------------------------------------

    def __init__(self):
        self.open_config()
        self.database_file_path = self.get_database_path()

        exists_db = exists(self.database_file_path)

        self.connection = sqlite3.connect(
            self.database_file_path,
            check_same_thread=False,
            isolation_level=None,
        )
        self.cursor = self.connection.cursor()

        if not exists_db:
            self.create_table()
        else:
            self.assert_schema()

    # -------------------------------------------------------------------------
    # Configurations
    # -------------------------------------------------------------------------

    def open_config(self):
        """
        Reads and saves the configuration file.
        """
        config_file = "./config.ini"
        self.config = ConfigParser(interpolation=ExtendedInterpolation())
        self.config.read(config_file)

    def get_database_path(self):
        path = self.config['database']['path']
        filename = self.config['database']['filename']
        return "{0}/{1}".format(path, filename)

    def assert_schema(self):
        """Refuse a database that is not the v4 catalog schema.

        A legacy database.db would fail row by row (the old tables have
        different shapes and the new ones are missing) while the crawl
        still exits with a dump that is not v4. Failing loudly beats
        shipping a broken artifact to tts.
        """
        tables = {row[0] for row in self.cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        missing = [table for table in REQUIRED_TABLES if table not in tables]
        if missing:
            raise RuntimeError(
                "database.db is not the v4 catalog schema (missing: {}). "
                "Legacy dumps cannot be migrated in place -- run 'make clean' "
                "and crawl again.".format(', '.join(missing)))

        # v5 moved `semester` from course_unit to occurrence. A v4 dump has
        # all the required tables, so the check above passes; catch it by
        # shape and point at the one-off migration.
        occurrence_columns = {row[1] for row in self.cursor.execute(
            "PRAGMA table_info(occurrence)")}
        course_unit_columns = {row[1] for row in self.cursor.execute(
            "PRAGMA table_info(course_unit)")}
        if 'semester' not in occurrence_columns or 'semester' in course_unit_columns:
            raise RuntimeError(
                "database.db is the v4 catalog schema (semester on course_unit, "
                "not on occurrence). Migrate it with 'python "
                "./scripts/migrate_dump_to_v5.py' (keeps a database.v4.db "
                "backup) or run 'make clean' and crawl again.")

    def create_table(self):
        sql_script = open("./scrapper/database/dbs/create_db_sqlite3.sql").read()
        sql_commands = sql_script.split(";")
        for command in sql_commands:
            self.cursor.execute(command)
            self.connection.commit()

    # -------------------------------------------------------------------------
    # SQL interaction
    # -------------------------------------------------------------------------

    def execute(self, command, arguments=None):
        if arguments is None:
            self.cursor.execute(command)
        else:
            self.cursor.execute(command, arguments)
        self.connection.commit()

    # -------------------------------------------------------------------------
    # Insert functions
    # -------------------------------------------------------------------------

    def mark_incomplete(self, reason):
        """Record a data anomaly that kept an entity out of the dump.

        Guard skips are not write failures, but they leave the catalog
        silently incomplete, so they are surfaced the same way: meta.py
        refuses to stamp an incomplete run until the marker is deleted
        after inspecting the crawl logs.
        """
        try:
            marker = os.path.join(
                os.path.dirname(self.database_file_path), INCOMPLETE_MARKER)
            with open(marker, 'a') as handle:
                handle.write(reason.strip() + '\n')
        except OSError as e:
            print("[ERR] - could not write the incomplete marker :: {}".format(e))

    def mark_failed_write(self):
        """Record that the crawl produced a row that could not be written.

        The spider is also stopped (the pipelines do that), but the scrapy
        command itself exits 0 either way -- this marker is what the make
        workflow can see, so a partial dump is never stamped as fresh.
        """
        try:
            marker = os.path.join(
                os.path.dirname(self.database_file_path), FAILED_WRITE_MARKER)
            with open(marker, 'w') as handle:
                handle.write(datetime.now(timezone.utc).isoformat() + '\n')
        except OSError as e:
            print("[ERR] - could not write the failure marker :: {}".format(e))

    def insert(self, table_name, item):
        """
        Insert a scraped row, replacing any previous row with the same key.

        INSERT OR REPLACE keeps re-crawls idempotent: running a spider
        again refreshes rows in place instead of failing on duplicates.

        Write errors propagate: the item pipelines stop the crawl when one
        occurs, because a dump with silently missing rows would abort the
        tts ingest anyway.
        """
        sql = "INSERT OR REPLACE INTO `{0}` (`{1}`) VALUES ({2})"
        columns = "`, `".join(item.keys())
        values = ", ".join("?" for _ in item.values())
        prepare = sql.format(table_name, columns, values)
        self.execute(prepare, list(item.values()))
