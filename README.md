# University of Porto Scrapper - *UPS!*

Python solution to extract the university course catalog — faculties, courses,
course units and their yearly occurrences — from the different Faculties of
University of Porto.

The resulting SQLite dump is the catalog source for the
[tts](https://github.com/NIAEFEUP/tts) backend
([tts#1007](https://github.com/NIAEFEUP/tts/issues/1007)).

## Requirements

- docker-ce
- docker-compose
**or**
- python >=3.8
- make

**If you don't have docker**, you can use python locally in your machine **or** create a virtual environment. In this case make sure python version is `>=3.8`.

### Local python

```bash
pip install -r ./src/requirements.txt   # Install dependencies
```

### Virtual environment

```bash
python -m venv venv_scrapper            # Create virtual environment
source ./venv_scrapper/bin/activate        # Activate virtual environment
pip install -r ./src/requirements.txt   # Install dependencies
```

## Quick start

### :wrench: Configure

1. Create a `.env` example from the `.env.example` file

```bash
cd src && cp .env.example .env
```

2. Change the following fields in the `.env` file:

- `TTS_SCRAPY_USER`: replace with your `up` number (e.g `up201812345`).
- `TTS_SCRAPY_YEAR`: replace with the year you want to scrap (e.g. 2022 is for the 2022/2023 school year).
- `TTS_SCRAPY_PASSWORD`: replace with your `sigarra` password.

```env
TTS_SCRAPY_YEAR=2023
TTS_SCRAPY_USER=username
TTS_SCRAPY_PASSWORD=password
```

### :dash: Run

- Gathering data (faculties, then each faculty's course listings, then the
  course units offered by each course, then scrape metadata). Both `make` and
  `make smoke` rebuild the database from scratch first, so the dump always
  reflects exactly the last crawl — rows that disappeared from Sigarra never
  linger:

```bash
docker-compose run scrapper make
# or 
cd ./src && make
```

- Scoped crawl for development — FEUP's listing and the FEUP trio (L.EIC,
  M.EIC, MESW; the committed tts fixture's scope) only:

```bash
cd ./src && make smoke COURSES=22841,22862,10861
```

> Upgrading from the pre-v4 scraper? Delete the old `database.db` once
> (`make clean`). The new schema is not compatible, and the scraper now
> refuses to run against a legacy dump.

- Dumping data:

```bash
docker-compose run scrapper make dump
# or
cd ./src && make dump
```

- Upload data to temporary online storage:

```bash
docker-compose run scrapper make upload
# or
cd ./src && make upload
```

- Clean database:

```bash
docker-compose run scrapper make clean
# or
cd ./src && make clean
```

## :outbox_tray: Delivering the catalog to tts

`./src/scrapper/database/dbs/database.db` is the artifact tts consumes.

1. Copy it to the tts repository root as `database.db`.
2. In tts, from the backend workspace (the commands are registered in
   `apps/backend/package.json`, not the root), validate the dump first, then
   upsert the catalog (non-destructive, safe to run against any host,
   including production):

```bash
cd apps/backend
bun run catalog:ingest --dry-run
bun run catalog:ingest
```

The tts ingest trusts the dump, so the spiders enforce every guarantee at the
source:

- `ects` is always numeric — comma decimals (`4,5`) are parsed while scraping
- `course_unit_year` is always present and within 1..6
- `course_type` is one of Sigarra's degree-cycle codes: `L`, `MI`, `M` or `D`
- text columns carry no stray whitespace
- course units are keyed by Sigarra's stable course-unit id (`pv_ucurr_id`),
  so a unit shared by several courses is recognizably the same subject
- an occurrence page listing several courses belongs to its responsible course
- annual units (`A`) emit a single row pinned to semester 1 — an accepted
  product decision: the tts `CourseUnit.semester` column is a 1|2 scalar and
  `Occurrence`'s `(id, year)` key forbids two rows per annual unit, exactly as
  the pre-v4 extractor already collapsed them. Annual UCs therefore appear in
  the semester-1 view only; representing them per semester would be a tts
  contract change, not a scraper one.

## :triangular_ruler: Database design

Editable source: [`docs/schema.drawio`](./docs/schema.drawio) — after editing
it, export `docs/schema.4.0.png` from the drawio app.

```mermaid
erDiagram
    faculty ||--o{ faculty_course : offers
    course ||--o{ faculty_course : "listed on"
    course ||--o{ course_unit : includes
    course_unit ||--o{ occurrence : "runs as"

    faculty {
        varchar acronym PK
        text name
    }
    course {
        int id PK "Sigarra pv_curso_id"
        varchar acronym
        varchar name
        varchar course_type "L | MI | M | D"
        int year "academic year"
        varchar url
    }
    faculty_course {
        varchar faculty_id PK "FK faculty.acronym"
        int course_id PK "FK course.id"
    }
    course_unit {
        int course_id PK "FK course.id"
        int sigarra_uc_id PK "Sigarra pv_ucurr_id"
        varchar acronym
        varchar name
        smallint semester "1 | 2"
        smallint course_unit_year "1..6"
    }
    occurrence {
        int id PK "Sigarra pv_ocorrencia_id"
        int year PK
        int course_id FK
        int sigarra_uc_id FK
        float ects
        varchar url
        varchar hash
    }
```

## :mag: Inspect

To inspect the scrapy engine, use `scrapy shell "url"`

Example:

```
root@00723f950c71:/scrapper# scrapy shell "https://sigarra.up.pt/fcnaup/pt/cur_geral.cur_planos_estudos_view?pv_plano_id=2523&pv_ano_lectivo=2017&pv_tipo_cur_sigla=D&pv_origem=CUR"
2017-10-24 20:51:35 [scrapy.utils.log] INFO: Scrapy 1.4.0 started (bot: scrapper)
...
>>> open('dump.html', 'wb').write(response.body)
63480
>>> response.xpath('//*[@id="anos_curr_div"]/div').extract()
```

## :page_with_curl: More information

- This repository contains useful scripts. Check the  `./src/scripts` folder.
- For some information of how the `sqlite3` database is generated check the `./src/scrapper/database/dbs` folder.
- Configurations can be done in the `./src/config.ini` file.
