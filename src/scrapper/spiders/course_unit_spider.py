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
            if response_body.get('authenticated'):
                self.log("Successfully logged in. Let's start crawling!")
                return self.courseRequests()
            authenticated = response_body.get('authenticated')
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
        # Kept open for the crawl: guard skips mark the dump incomplete
        # through it (see Database.mark_incomplete).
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

        # A course can be offered by several faculties, but any
        # participating faculty's Sigarra serves its occurrence listing,
        # so crawl the listing once, under the first faculty.
        courses = {}
        for course_id, year, faculty_id in rows:
            courses.setdefault(course_id, (year, faculty_id))

        if self.course_ids:
            wanted = {int(c) for c in str(self.course_ids).split(',')}
            courses = {cid: info for cid, info in courses.items()
                       if cid in wanted}
        if self.limit:
            courses = dict(list(courses.items())[:int(self.limit)])

        self.log("Crawling {} courses".format(len(courses)))

        for course_id, (year, faculty_id) in courses.items():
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

            yield scrapy.http.Request(
                url=response.urljoin(href),
                meta=response.meta,
                callback=self.extractCourseUnitInfo)

    def extractCourseUnitInfo(self, response):
        course_unit_id = query_param(response.url, 'pv_ocorrencia_id')

        if course_unit_id in self.visited_occurrences:
            # Another course context already claimed this occurrence.
            return

        name = clean_text(response.xpath(
            'string(//div[@id="conteudoinner"]/h1[2])').get())
        # Checks if the course unit page is valid.
        # If name == 'Sem Resultados', then it is not.
        if not name or name == 'Sem Resultados':
            return

        # Sigarra's stable course-unit id. It never shows up in the page
        # URL, but the occurrence page links it through pv_ucurr_id (the
        # "Outras ocorrências" option and the schedule searches).
        sigarra_uc_id = self.extract_sigarra_uc_id(response)
        if sigarra_uc_id is None:
            self.db.mark_incomplete(
                "occurrence {} ({}): no pv_ucurr_id on the page".format(
                    course_unit_id, name))
            self.logger.warning(
                "No pv_ucurr_id found on {} -- skipping".format(response.url))
            return

        # Occurrence header, e.g. 'Ocorrência: 2026/2027 - 1S'.
        year, period = parse_occurrence_period(
            response.css('#conteudoinner > h2::text').extract_first())
        semester = semester_from_period(period)
        if year is None or semester is None:
            # 'SP' and friends: the unit has no edition this year.
            self.logger.info(
                "Occurrence {} has no running edition ({!r}) -- skipping".format(
                    course_unit_id, period))
            return

        acronym = self.extract_acronym(response)
        if acronym is None:
            # course_unit.acronym is NOT NULL: an Occurrence whose
            # CourseUnit failed to write would abort the tts ingest.
            self.db.mark_incomplete(
                "occurrence {} ({}): no acronym on the page".format(
                    course_unit_id, name))
            self.logger.warning(
                "Occurrence {} ({}) has no acronym -- skipping".format(
                    course_unit_id, name))
            return

        # The crawling course's own row in the study-cycle table carries
        # the curricular year and the ects of the unit in that course's
        # plan, so the legacy course_metadata crawl is folded into this
        # visit. Other courses listed on the page are NOT emitted: each
        # is crawled through its own pesquisa (or shares the occurrence
        # with this course, which the tts model attributes to one owner).
        offering = self.extract_offering(response, course_unit_id)
        if offering is None:
            self.db.mark_incomplete(
                "occurrence {} ({}): no study-cycle row for course {}".format(
                    course_unit_id, name, response.meta['course_id']))
            self.logger.warning(
                "Occurrence {} ({}) has no study-cycle row for course {} "
                "-- skipping".format(course_unit_id, name,
                                     response.meta['course_id']))
            return
        course_unit_year, ects = offering

        # Every guard passed: this course context claims the occurrence,
        # and the pair below is written together. If any guard above had
        # failed, another course's pending request for the same
        # occurrence could still claim it.
        self.visited_occurrences.add(course_unit_id)

        yield CourseUnit(
            course_id=response.meta['course_id'],
            sigarra_uc_id=sigarra_uc_id,
            acronym=acronym,
            name=name,
            semester=semester,
            course_unit_year=course_unit_year,
        )

        yield Occurrence(
            id=int(course_unit_id),
            year=year,
            course_id=response.meta['course_id'],
            sigarra_uc_id=sigarra_uc_id,
            ects=ects,
            url=response.url,
            hash='',
        )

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

        primary = None
        for href in response.xpath(
                '//a[contains(@href, "ucurr_geral.ficha_uc_list")]/@href').extract():
            value = query_param(href, 'pv_ucurr_id')
            try:
                primary = int(value)
                break
            except (TypeError, ValueError):
                continue

        chosen = primary if primary is not None else ids[0]
        self.logger.warning(
            "%s carries multiple pv_ucurr_id values %s -- using %s",
            response.url, sorted(set(ids)), chosen)
        return chosen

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
