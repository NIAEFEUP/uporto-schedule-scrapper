import sqlite3
from configparser import ConfigParser, ExtendedInterpolation


class Dump:

    def __init__(self):
        self.open_config()

    def open_config(self):
        """
        Reads and saves the configuration file. 
        """
        config_file = "./config.ini"
        self.config = ConfigParser(interpolation=ExtendedInterpolation())
        self.config.read(config_file)

    def get_dump_filepath(self):
        file_path = self.config['dump']['path']
        dump_filename = self.config['dump']['filename']
        return "{0}/{1}".format(file_path, dump_filename)

    def get_db_filepath(self):
        file_path = self.config['database']['path']
        filename = self.config['database']['filename']
        return "{0}/{1}".format(file_path, filename)

    def dump(self):
        dump_filepath = self.get_dump_filepath()
        db_filepath = self.get_db_filepath()
        con = sqlite3.connect(db_filepath)
        cursor = con.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
        tables = [row[0] for row in cursor.fetchall()]
        f = open(dump_filepath, 'w', encoding="utf-8")
        for table in tables:
            self.dump_table(table, con, f)
        f.close()

    def dump_table(self, table, con, f):
        cursor = con.cursor()
        cursor.execute("PRAGMA table_info({})".format(table))

        columns = [row[1] for row in cursor.fetchall()]

        for line in con.iterdump():
            if line.startswith("INSERT") and "\"{}\"".format(table) in line:
                insert_stmt = "INSERT INTO {} ({}) VALUES ".format(table, ", ".join(columns))
                values = line.split("VALUES")[1].strip()
                f.write(insert_stmt + values + "\n")


if __name__ == '__main__':
    dump = Dump()
    dump.dump()
