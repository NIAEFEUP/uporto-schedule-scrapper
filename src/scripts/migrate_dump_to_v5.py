# -*- coding: utf-8 -*-
"""Migrate a v4 scraper dump to the v5 shape (semester on occurrence).

The full v4 dump predates the semester move: `course_unit.semester` held
the value, which cannot represent a unit taught in both semesters (Sigarra
creates one occurrence per semester for those, and tts now models that).
This one-off helper rewrites a v4 `database.db` in place, keeping a
`database.v4.db` backup:

- `course_unit` loses `semester`;
- `occurrence` gains `semester`, read from the original unit for units with
  a single occurrence, and from each occurrence page for units with several
  (the v4 dump cannot tell which semester each occurrence was);
- `meta.schema_version` becomes 5.

Run it in the scraper container (it needs the Sigarra network and the
scraper's Python):

    python ./scripts/migrate_dump_to_v5.py

The fetch is polite: one request every `--delay` seconds (default 3,
Sigarra's Crawl-delay), only for the duplicated occurrences.
"""

import argparse
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scrapper.utils.normalize import semester_from_period  # noqa: E402

USER_AGENT = 'NIAEFEUP Scrapper (ni.fe.up.pt)'
# Sigarra redirects an occurrence page to its responsible faculty with a
# meta refresh when requested under another one; follow a couple of hops.
MAX_META_HOPS = 3


def open_config():
    from configparser import ConfigParser, ExtendedInterpolation

    config = ConfigParser(interpolation=ExtendedInterpolation())
    config.read('./config.ini')
    return config


def fetch_semester(occurrence_id, faculty):
    url = ('https://sigarra.up.pt/{}/pt/ucurr_geral.ficha_uc_view'
           '?pv_ocorrencia_id={}'.format(faculty, occurrence_id))
    for _ in range(MAX_META_HOPS):
        request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                html = response.read().decode('utf-8', 'replace')
        except Exception as error:  # network/HTTP: fall back to the unit value
            print('    [warn] occurrence {}: {}'.format(occurrence_id, error))
            return None

        meta = re.search(r'content="0;\s*url=([^"]+)"', html, re.IGNORECASE)
        if meta:
            url = urllib.parse.urljoin(url, meta.group(1).strip())
            continue

        match = re.search(
            r'Ocorr[êe]ncia:\s*\d{4}\s*/\s*\d{4}\s*-\s*([A-Z0-9]+)', html)
        if not match:
            return None
        return semester_from_period(match.group(1))
    return None


def faculty_by_course(connection):
    rows = connection.execute(
        "SELECT course_id, faculty_id FROM faculty_course "
        "ORDER BY course_id, faculty_id").fetchall()
    by_course = {}
    for course_id, faculty_id in rows:
        by_course.setdefault(course_id, faculty_id)
    return by_course


def read_v4(connection):
    data = {
        'faculty': connection.execute(
            "SELECT acronym, name FROM faculty").fetchall(),
        'course': connection.execute(
            "SELECT id, acronym, name, course_type, year, url FROM course").fetchall(),
        'faculty_course': connection.execute(
            "SELECT faculty_id, course_id FROM faculty_course").fetchall(),
        'course_unit': connection.execute(
            "SELECT course_id, sigarra_uc_id, acronym, name, course_unit_year "
            "FROM course_unit").fetchall(),
        'unit_semester': {
            (row[0], row[1]): row[2]
            for row in connection.execute(
                "SELECT course_id, sigarra_uc_id, semester FROM course_unit")
        },
        'occurrence': connection.execute(
            "SELECT id, year, course_id, sigarra_uc_id, ects, url, hash "
            "FROM occurrence").fetchall(),
        'meta': connection.execute("SELECT key, value FROM meta").fetchall(),
    }
    return data


def write_v5(connection, data, ddl_path, delay):
    with open(ddl_path) as ddl:
        for statement in ddl.read().split(';'):
            if statement.strip():
                connection.execute(statement)

    connection.executemany(
        "INSERT INTO faculty (acronym, name) VALUES (?, ?)", data['faculty'])
    connection.executemany(
        "INSERT INTO course (id, acronym, name, course_type, year, url) "
        "VALUES (?, ?, ?, ?, ?, ?)", data['course'])
    connection.executemany(
        "INSERT INTO faculty_course (faculty_id, course_id) VALUES (?, ?)",
        data['faculty_course'])
    connection.executemany(
        "INSERT INTO course_unit (course_id, sigarra_uc_id, acronym, name, "
        "course_unit_year) VALUES (?, ?, ?, ?, ?)", data['course_unit'])

    by_unit = {}
    for row in data['occurrence']:
        by_unit.setdefault((row[2], row[3]), []).append(row)

    faculties = faculty_by_course(connection)
    fetched = 0
    for unit_key, rows in sorted(by_unit.items()):
        if len(rows) == 1:
            semesters = [data['unit_semester'].get(unit_key, 1)]
        else:
            semesters = []
            for row in rows:
                occurrence_id, course_id = row[0], row[2]
                faculty = faculties.get(course_id, 'feup')
                semester = fetch_semester(occurrence_id, faculty)
                semesters.append(semester or data['unit_semester'].get(unit_key, 1))
                fetched += 1
                if fetched % 25 == 0:
                    print('  fetched {}/{} duplicated occurrences'.format(
                        fetched, sum(len(r) for r in by_unit.values() if len(r) > 1)))
                time.sleep(delay)

        for row, semester in zip(rows, semesters):
            connection.execute(
                "INSERT INTO occurrence (id, year, course_id, sigarra_uc_id, "
                "semester, ects, url, hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (row[0], row[1], row[2], row[3], semester, row[4], row[5], row[6]))

    for key, value in data['meta']:
        if key == 'schema_version':
            value = '5'
        connection.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
    if not any(key == 'schema_version' for key, _ in data['meta']):
        connection.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', '5')")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--delay', type=float, default=3.0,
                        help='seconds between occurrence page fetches (default 3)')
    args = parser.parse_args()

    config = open_config()
    path = os.path.join(config['database']['path'], config['database']['filename'])
    ddl_path = os.path.join(
        config['database']['path'], 'create_db_sqlite3.sql')

    if not os.path.exists(path):
        print('[ERR] no database at {}'.format(path))
        return 1

    columns = [row[1] for row in sqlite3.connect(path).execute(
        "PRAGMA table_info(occurrence)")]
    if 'semester' in columns:
        print('database is already v5 (occurrence.semester exists) -- nothing to do')
        return 0

    backup = path.replace('database.db', 'database.v4.db')
    if not os.path.exists(backup):
        os.replace(path, backup)
    else:
        os.remove(path)

    source = sqlite3.connect(backup)
    data = read_v4(source)
    source.close()

    temp = path + '.new'
    if os.path.exists(temp):
        os.remove(temp)
    target = sqlite3.connect(temp)
    write_v5(target, data, ddl_path, args.delay)
    target.commit()
    target.close()

    os.replace(temp, path)
    print('Migrated {} -> v5 (backup: {})'.format(path, backup))
    return 0


if __name__ == '__main__':
    sys.exit(main())
