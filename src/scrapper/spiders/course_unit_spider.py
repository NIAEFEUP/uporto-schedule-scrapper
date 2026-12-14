import getpass
import json
import logging

import scrapy
from scrapy.exceptions import CloseSpider
from urllib.parse import urlencode

from scrapper.settings import CONFIG, PASSWORD, USERNAME

from ..database.Database import Database
from ..items import CourseUnit, Occurrence
from ..utils.normalize import (
    clean_text,
    parse_course_unit_year,
    parse_ects,
    parse_occurrence_period,
    query_param,
    semester_from_period,
)


class CourseUnitSpider(scrapy.Spider):
    name = "course_units"
    allowed_domains = ['sigarra.up.pt']
    login_page_base = 'https://sigarra.up.pt/feup/pt/mob_val_geral.autentica'
    password = None

    # Optional dev filters, e.g.:
    #   scrapy crawl course_units -a course_ids=22841,10861 -a limit=5
    course_ids = None
    limit = None

    def __init__(self, *args, **kwargs):
        super(CourseUnitSpider, self).__init__(*args, **kwargs)
        self.user = CONFIG[USERNAME]
        self.password = CONFIG[PASSWORD]
        logging.getLogger('scrapy').propagate = False
        # Occurrence ids already claimed by a successful parse: every
        # other course context visiting the same page is skipped.
        self.visited_occurrences = set()
        # (course, occurrence) requests already scheduled. An occurrence
        # can be listed by the pesquisa of every course whose plan
        # includes it, so dedupe per pair, not per occurrence: when one
        # context fails to claim the page, another course's pending
        # request still can.
        self.scheduled_pairs = set()
        # Occurrence ids seen in any listing, ids written by any context,
        # and ids legitimately skipped ('SP': no edition this year). The
        # difference scheduled - written - skipped is what closed()
        # reports: an occurrence silently missing from the dump, no
        # matter which context failed or in what order.
        self.scheduled_occurrences = set()
        self.written_occurrences = set()
        self.skipped_occurrences = set()
        # Occurrences whose page is Sigarra's 'Sem Resultados' (listed for
        # the year but with no public data). A normal state, skipped like
        # the pre-v4 scraper did; counted for the closing summary.
        self.empty_occurrences = set()

    def format_login_url(self):
        return '{}?{}'.format(self.login_page_base, urlencode({
            'pv_login': self.user,
            'pv_password': self.password
        }))

    def start_requests(self):
        "This function is called before crawling starts."
        if self.password is None:
            self.password = getpass.getpass(prompt='Password: ', stream=None)

        yield scrapy.Request(url=self.format_login_url(),
                             callback=self.check_login_response,
                             errback=self.login_response_err)

    def login_response_err(self, failure):
        # The login request itself failed (network error, 404). Fail at
        # the cause instead of ending up with an empty crawl that only
        # meta.py's zero-occurrence check would catch.
        self.logger.error(
            "Sigarra login request failed: %r -- check the credentials and "
            "Sigarra availability", failure)
        raise CloseSpider('sigarra login request failed')

    def check_login_response(self, response):
        """Check the response returned by a login request to see if we are
        successfully logged in. Since we used the mobile login API endpoint,
        we can just check the status code.
        """
        if response.status == 200:
            try:
                response_body = json.loads(response.body)
            except ValueError:
                # A non-JSON body (an HTML error or proxy page, say):
                # treat it as a rejected login, not an opaque decode
                # error.
                self.logger.error(
                    "Sigarra login returned a non-JSON body -- treating it "
                    "as a failed login")
                raise CloseSpider('sigarra login failed')
            if isinstance(response_body, dict) and response_body.get('authenticated'):
                self.log("Successfully logged in. Let's start crawling!")
                return self.courseRequests()
            authenticated = (
                response_body.get('authenticated')
                if isinstance(response_body, dict) else response_body)
        else:
            authenticated = None

        # Without an authenticated session the crawl is silently empty.
        # The make recipe's meta step would refuse to stamp such a run,
        # but failing here makes the cause obvious immediately.
        self.logger.error(
            "Sigarra login failed (status %s, authenticated=%s) -- check "
            "TTS_SCRAPY_USER and TTS_SCRAPY_PASSWORD",
            response.status, authenticated)
        raise CloseSpider('sigarra login failed')

    def courseRequests(self):
        print("Gathering course units")
        # The object is kept for mark_incomplete, which only needs
        # database_file_path; the connection is closed after the SELECT.
        db = Database()
        self.db = db

        sql = """
            SELECT course.id, course.year, faculty_course.faculty_id
            FROM course
            JOIN faculty_course ON faculty_course.course_id = course.id
            ORDER BY course.id, faculty_course.faculty_id
        """
        db.cursor.execute(sql)
        rows = db.cursor.fetchall()
        db.connection.close()

        # A joint course is offered by several faculties, and each faculty's
        # occurrence listing can be a different subset (e.g. FCUP's L.EIC
        # listing omits units only listed by FEUP). Crawl every participating
        # faculty's listing; extractCourseUnits dedupes per (course,
        # occurrence), so the union is exactly the course's full plan.
        listings = []
        for course_id, year, faculty_id in rows:
            listings.append((course_id, year, faculty_id))

        if self.course_ids:
            wanted = {int(c) for c in str(self.course_ids).split(',')}
            listings = [row for row in listings if row[0] in wanted]
        if self.limit:
            allowed = {row[0] for row in listings[:int(self.limit)]}
            listings = [row for row in listings if row[0] in allowed]

        self.log("Crawling {} course listings across {} faculties".format(
            len({row[0] for row in listings}), len({row[2] for row in listings})))

        for course_id, year, faculty_id in listings:
            yield scrapy.http.Request(
                url='https://sigarra.up.pt/{}/pt/ucurr_geral.pesquisa_ocorr_ucs_list?pv_ano_lectivo={}&pv_curso_id={}'.format(
                    faculty_id, year, course_id),
                meta={'course_id': course_id},
                callback=self.extractSearchPages)

    def extractSearchPages(self, response):
        last_page_url = response.css(
            ".paginar-saltar-barra-posicao > div:last-child > a::attr(href)").extract_first()
        last_page = int(query_param(last_page_url, 'pv_num_pag') or 1)
        for x in range(1, last_page + 1):
            yield scrapy.http.Request(
                url=response.url + "&pv_num_pag={}".format(x),
                meta=response.meta,
                callback=self.extractCourseUnits)

    def extractCourseUnits(self, response):
        course_units_table = response.css("table.dados .d")

        for course_unit_row in course_units_table:
            href = course_unit_row.css(".t > a::attr(href)").extract_first()
            course_unit_id = query_param(href, 'pv_ocorrencia_id')
            if course_unit_id is None:
                continue
            pair = (response.meta['course_id'], course_unit_id)
            if pair in self.scheduled_pairs:
                # Already scheduled through this course's listing.
                continue
            self.scheduled_pairs.add(pair)
            self.scheduled_occurrences.add(course_unit_id)

            yield scrapy.http.Request(
                url=response.urljoin(href),
                meta=response.meta,
                callback=self.extractCourseUnitInfo)

    def extractCourseUnitInfo(self, response):
        course_unit_id = query_param(response.url, 'pv_ocorrencia_id')
        course_id = response.meta['course_id']

        name = clean_text(response.xpath(
            'string(//div[@id="conteudoinner"]/h1[2])').get())
        # Checks if the course unit page is valid.
        # If name == 'Sem Resultados', then it is not.
        page_valid = bool(name) and name != 'Sem Resultados'

        if course_unit_id in self.visited_occurrences:
            # Another course context already wrote this occurrence. The
            # occurrence is in the dump, but THIS course's plan may also
            # include the unit: emit its CourseUnit (no occurrence -- one
            # owner per Sigarra occurrence) from its own study-cycle row.
            if page_valid:
                sigarra_uc_id = self.extract_sigarra_uc_id(response)
                offering = self.extract_offering(response, course_unit_id)
                if sigarra_uc_id is None:
                    self.db.mark_incomplete(
                        "course_unit for course {} at occurrence {} ({}): no "
                        "pv_ucurr_id".format(course_id, course_unit_id, name))
                elif offering is None:
                    self.db.mark_incomplete(
                        "course_unit for course {} at occurrence {} ({}): no "
                        "valid study-cycle row".format(
                            course_id, course_unit_id, name))
                else:
                    course_unit_year, _ects = offering
                    acronym = self.extract_acronym(response)
                    if acronym is None:
                        self.db.mark_incomplete(
                            "course_unit for course {} at occurrence {} ({}): "
                            "no acronym".format(course_id, course_unit_id, name))
                    else:
                        yield CourseUnit(
                            course_id=course_id,
                            sigarra_uc_id=sigarra_uc_id,
                            acronym=acronym,
                            name=name,
                            course_unit_year=course_unit_year,
                        )
            return

        # The occurrence-level guards below never write the occurrence.
        # They do not mark the dump incomplete directly: another course
        # context may still claim the same page, and closed() reports
        # only occurrences no context managed to write.
        if not page_valid:
            if name == 'Sem Resultados':
                # 'Sem Resultados': Sigarra's normal no-data state for a
                # listed occurrence (the pre-v4 scraper skipped these
                # silently). Legitimate skip; nothing could be ingested.
                self.empty_occurrences.add(course_unit_id)
                self.skipped_occurrences.add(course_unit_id)
                self.logger.info(
                    "Occurrence %s has no results page -- skipping",
                    course_unit_id)
            else:
                # 200 without a heading: a malformed page, not the normal
                # empty state. Leave it eligible for closed()'s anomaly
                # report.
                self.logger.warning(
                    "Occurrence %s has no valid heading -- no context can "
                    "write it", course_unit_id)
            return

        # Sigarra's stable course-unit id. It never shows up in the page
        # URL, but the occurrence page links it through pv_ucurr_id (the
        # "Outras ocorrências" option and the schedule searches).
        sigarra_uc_id = self.extract_sigarra_uc_id(response)
        if sigarra_uc_id is None:
            self.logger.warning(
                "No usable pv_ucurr_id found on %s -- no context can write "
                "occurrence %s", response.url, course_unit_id)
            return

        # Occurrence header, e.g. 'Ocorrência: 2026/2027 - 1S'.
        year, period = parse_occurrence_period(
            response.css('#conteudoinner > h2::text').extract_first())
        if year is None:
            self.logger.warning(
                "Occurrence %s has a malformed header (%r) -- no context can "
                "write it", course_unit_id, period)
            return
        semester = semester_from_period(period)
        if semester is None:
            if period == 'SP':
                # 'SP': no edition this year. The only legitimate
                # non-edition marker -- not an anomaly.
                self.skipped_occurrences.add(course_unit_id)
                self.logger.info(
                    "Occurrence %s has no running edition (%r) -- skipping",
                    course_unit_id, period)
                return
            # Any other unsupported period is unexpected: leave it out of
            # skipped_occurrences so closed() reports the missing
            # occurrence instead of hiding it.
            self.logger.warning(
                "Occurrence %s has an unsupported period (%r) -- no context "
                "can write it", course_unit_id, period)
            return

        acronym = self.extract_acronym(response)
        if acronym is None:
            # course_unit.acronym is NOT NULL: an Occurrence whose
            # CourseUnit failed to write would abort the tts ingest.
            self.logger.warning(
                "Occurrence %s (%s) has no acronym -- no context can write "
                "it", course_unit_id, name)
            return

        # The crawling course's own row in the study-cycle table carries
        # the curricular year and the ects of the unit in that course's
        # plan, so the legacy course_metadata crawl is folded into this
        # visit. Other courses listed on the page are NOT emitted: each
        # is crawled through its own pesquisa (or shares the occurrence
        # with this course, which the tts model attributes to one owner).
        offering = self.extract_offering(response, course_unit_id)
        if offering is None:
            # Real per-course gap: the occurrence may still be written by
            # another course, but this course's unit is missing.
            self.db.mark_incomplete(
                "course_unit for course {} at occurrence {} ({}): no valid "
                "study-cycle row".format(course_id, course_unit_id, name))
            return
        course_unit_year, ects = offering

        # Every guard passed: this course context claims the occurrence,
        # and the pair below is written together.
        self.visited_occurrences.add(course_unit_id)
        self.written_occurrences.add(course_unit_id)

        yield CourseUnit(
            course_id=course_id,
            sigarra_uc_id=sigarra_uc_id,
            acronym=acronym,
            name=name,
            course_unit_year=course_unit_year,
        )

        yield Occurrence(
            id=int(course_unit_id),
            year=year,
            course_id=course_id,
            sigarra_uc_id=sigarra_uc_id,
            semester=semester,
            ects=ects,
            url=response.url,
            hash='',
        )

    def closed(self, reason):
        """After the crawl: report occurrences no context managed to write.

        Page-level guards never write anything, but a later course
        context can still claim the same page, so the judgment belongs
        here, once every request has run -- and it is silent for the
        legitimate 'SP' skips.
        """
        db = getattr(self, 'db', None)
        if db is None:
            return
        if self.empty_occurrences:
            self.logger.info(
                "%d occurrence pages had no results (Sem Resultados) and were "
                "skipped", len(self.empty_occurrences))
        missing = (
            self.scheduled_occurrences
            - self.written_occurrences
            - self.skipped_occurrences
        )
        for course_unit_id in sorted(missing):
            db.mark_incomplete(
                "occurrence {} was listed but no course context could write "
                "it (see the crawl warnings for the guard that skipped it)"
                .format(course_unit_id))

    def extract_sigarra_uc_id(self, response):
        """Sigarra's stable course-unit id, from the occurrence page.

        The "Outras ocorrências" option (ucurr_geral.ficha_uc_list) is
        the authoritative link; the schedule searches carry the same id
        as a fallback. If a page ever carries more than one distinct
        pv_ucurr_id, prefer the ficha_uc_list one and warn: this id is
        the course-unit identity key, and a silent mismatch would
        corrupt the catalog.
        """
        ids = []
        for href in response.xpath(
                '//a[contains(@href, "pv_ucurr_id=")]/@href').extract():
            value = query_param(href, 'pv_ucurr_id')
            if value is None:
                continue
            try:
                ids.append(int(value))
            except ValueError:
                continue

        if not ids:
            return None

        if len(set(ids)) == 1:
            return ids[0]

        # Several distinct ids on one page: only the authoritative
        # "Outras ocorrências" (ficha_uc_list) link is trusted. Without
        # it, the identity key would be a guess, so refuse -- the
        # occurrence is reported as unwritten by closed() instead of
        # letting a wrong id corrupt the catalog.
        for href in response.xpath(
                '//a[contains(@href, "ucurr_geral.ficha_uc_list")]/@href').extract():
            value = query_param(href, 'pv_ucurr_id')
            try:
                primary = int(value)
                break
            except (TypeError, ValueError):
                continue
        else:
            primary = None

        self.logger.warning(
            "%s carries multiple pv_ucurr_id values %s (authoritative link: "
            "%s)", response.url, sorted(set(ids)), primary)
        return primary

    def extract_acronym(self, response):
        for label in ('Sigla', 'Acronym'):
            value = response.xpath(
                '//div[@id="conteudoinner"]/table[@class="formulario"][1]'
                '//td[starts-with(text(), "{}")]/following-sibling::td[1]/text()'.format(
                    label)).get()
            if value is not None:
                return clean_text(value)
        return None

    def extract_offering(self, response, course_unit_id):
        """The crawling course's row in the 'Ciclos de Estudo/Cursos' table.

        Columns: Sigla | Nº de Estudantes | Plano de Estudos |
        Anos Curriculares | Créditos UCN | Créditos ECTS | ...
        Returns (course_unit_year, ects) or None when the course has no
        valid row on this page.
        """
        table = response.xpath(
            '//h3[text()="Ciclos de Estudo/Cursos"]/following-sibling::table[1]')

        for row in table.xpath('.//tr'):
            course_id = query_param(
                row.xpath('.//td[1]//a/@href').extract_first(), 'pv_curso_id')
            if course_id is None or int(course_id) != response.meta['course_id']:
                continue

            course_unit_year = parse_course_unit_year(
                row.xpath('string(.//td[4])').get())
            ects = parse_ects(row.xpath('string(.//td[6])').get())
            if course_unit_year is None or ects is None:
                self.logger.warning(
                    "Occurrence {}: course {} has no valid curricular year "
                    "or ects -- skipping its row".format(course_unit_id, course_id))
                return None

            return course_unit_year, ects
        return None
