import sqlite3
from os.path import exists
from configparser import ConfigParser, ExtendedInterpolation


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
