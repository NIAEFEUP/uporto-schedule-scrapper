
--
-- University of Porto catalogue - SQLite schema v5
--
-- The dump feeds the tts backend catalog (NIAEFEUP/tts#1007) and mirrors
-- its university-catalog contract:
--   faculty + faculty_course + course -> Faculty / FacultyCourse / Course
--   course_unit                       -> CourseUnit (per-course subject)
--   occurrence                        -> Occurrence (composite PK id + year,
--                                        semester per occurrence)
--   meta                              -> scrape provenance (not ingested)
--
-- v5 moved `semester` from `course_unit` to `occurrence`: a unit taught in
-- both semesters has two occurrences in the same academic year. A v4 dump
-- can be migrated with `python ./scripts/migrate_dump_to_v5.py`.
--
-- The only consumer is the tts ingest: copy database.db to the tts repo
-- root and run `bun run catalog:ingest` there.
--
-- Foreign keys are declared for documentation: enforcement stays off
-- during scraping (sqlite default) so crawl order never matters, and
-- the tts ingest validates referential integrity before writing.
--

CREATE TABLE `faculty` (
  `acronym` varchar(10) PRIMARY KEY ,
  `name` text
);

-- --------------------------------------------------------
--
-- Table structure for table `course`
--

CREATE TABLE `course` (
  `id` INTEGER PRIMARY KEY,
  `acronym` varchar(10) NOT NULL,
  `name` varchar(200) NOT NULL,
  `course_type` varchar(2) NOT NULL,
  `year` int(11) NOT NULL,
  `url` varchar(2000) NOT NULL
);

-- --------------------------------------------------------
--
-- Table structure for table `faculty_course`
--
-- One row per (faculty, course) offering: joint degrees (e.g. PRODEB)
-- are linked to every participating faculty.
--

CREATE TABLE `faculty_course` (
  `faculty_id` varchar(10) NOT NULL,
  `course_id` int(11) NOT NULL,
  PRIMARY KEY (`faculty_id`, `course_id`),
  FOREIGN KEY (`faculty_id`) REFERENCES `faculty`(`acronym`) ON DELETE CASCADE ON UPDATE CASCADE,
  FOREIGN KEY (`course_id`) REFERENCES `course`(`id`) ON DELETE CASCADE ON UPDATE CASCADE
);

-- --------------------------------------------------------
--
-- Table structure for table `course_unit`
--
-- The subject as it lives in one course's plan, keyed by Sigarra's
-- stable course-unit id (`pv_ucurr_id`) so units shared between
-- courses are recognizably the same subject.
--

CREATE TABLE `course_unit` (
  `course_id` int(11) NOT NULL,
  `sigarra_uc_id` int(11) NOT NULL,
  `acronym` varchar(16) NOT NULL,
  `name` varchar(200) NOT NULL,
  `course_unit_year` smallint(6) NOT NULL,
  PRIMARY KEY (`course_id`, `sigarra_uc_id`),
  FOREIGN KEY (`course_id`) REFERENCES `course`(`id`) ON DELETE CASCADE ON UPDATE CASCADE
);

-- --------------------------------------------------------
--
-- Table structure for table `occurrence`
--
-- One row per (course unit, course, academic year, semester) in the
-- Sigarra catalog. A unit taught in both semesters legitimately has two
-- occurrences in the same academic year, so the semester lives here and
-- not on `course_unit`. `id` is Sigarra's `pv_ocorrencia_id`: it is
-- reused across academic years, so the primary key is the composite
-- (id, year).
--

CREATE TABLE `occurrence` (
  `id` int(11) NOT NULL,
  `year` int(11) NOT NULL,
  `course_id` int(11) NOT NULL,
  `sigarra_uc_id` int(11) NOT NULL,
  `semester` smallint(6) NOT NULL,
  `ects` float(4) NOT NULL,
  `url` varchar(2000) NOT NULL,
  `hash` varchar(64) NOT NULL DEFAULT '',
  PRIMARY KEY (`id`, `year`),
  FOREIGN KEY (`course_id`, `sigarra_uc_id`) REFERENCES `course_unit`(`course_id`, `sigarra_uc_id`) ON DELETE CASCADE ON UPDATE CASCADE
);

-- --------------------------------------------------------
--
-- Table structure for table `meta`
--
-- Scrape provenance: scrape_year, scraped_at and schema_version.
-- Replaces the legacy `info` table, which nothing consumed.
--

CREATE TABLE `meta` (
  `key` text PRIMARY KEY,
  `value` text NOT NULL
);
