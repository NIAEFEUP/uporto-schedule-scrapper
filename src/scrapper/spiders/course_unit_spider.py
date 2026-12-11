import getpass
import json
import logging

import scrapy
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
        # One visit per occurrence page: when several courses offer the
        # same occurrence, the page's study-cycle table carries every
        # course's row (curricular year + ects), so one visit is enough.
        self.visited_occurrences = set()
        self.known_course_ids = set()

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
        print('Login failed. SIGARRA\'s response: error type 404;\nerror message "{}"'.format(failure))
        print("Check your password")

    def check_login_response(self, response):
        """Check the response returned by a login request to see if we are
        successfully logged in. Since we used the mobile login API endpoint,
        we can just check the status code.
        """
        if response.status == 200:
            response_body = json.loads(response.body)
            if response_body['authenticated']:
                self.log("Successfully logged in. Let's start crawling!")
                return self.courseRequests()

    def courseRequests(self):
        print("Gathering course units")
        db = Database()

        sql = """
            SELECT course.id, course.year, faculty_course.faculty_id
            FROM course
            JOIN faculty_course ON faculty_course.course_id = course.id
            ORDER BY course.id, faculty_course.faculty_id
        """
        db.cursor.execute(sql)
        rows = db.cursor.fetchall()
        db.connection.close()

        # A course can be offered by several faculties, but any
        # participating faculty's Sigarra serves its occurrence listing,
        # so crawl the listing once, under the first faculty.
        courses = {}
        for course_id, year, faculty_id in rows:
            courses.setdefault(course_id, (year, faculty_id))
            self.known_course_ids.add(course_id)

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
            if course_unit_id in self.visited_occurrences:
                # Already scheduled through another course's listing.
                continue
            self.visited_occurrences.add(course_unit_id)

            yield scrapy.http.Request(
                url=response.urljoin(href),
                meta=response.meta,
                callback=self.extractCourseUnitInfo)

    def extractCourseUnitInfo(self, response):
        course_unit_id = query_param(response.url, 'pv_ocorrencia_id')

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

        # One row per known course in the study-cycle table: it carries
        # the curricular year and the ects of the unit in each course's
        # plan, so the legacy course_metadata crawl is folded into this
        # visit.
        offerings = self.extract_offerings(response, course_unit_id)
        if not offerings:
            self.logger.warning(
                "Occurrence {} ({}) lists no known course -- skipping".format(
                    course_unit_id, name))
            return

        # The occurrence belongs to its responsible course when that is a
        # known one, otherwise to the first known course on the page.
        responsible_id = self.extract_responsible_course_id(response)
        occurrence_course_id = next(
            (course_id for course_id, _, _ in offerings
             if course_id == responsible_id),
            offerings[0][0])

        for course_id, course_unit_year, ects in offerings:
            yield CourseUnit(
                course_id=course_id,
                sigarra_uc_id=sigarra_uc_id,
                acronym=acronym,
                name=name,
                semester=semester,
                course_unit_year=course_unit_year,
            )

        occurrence_ects = next(
            ects for course_id, _, ects in offerings
            if course_id == occurrence_course_id)

        yield Occurrence(
            id=int(course_unit_id),
            year=year,
            course_id=occurrence_course_id,
            sigarra_uc_id=sigarra_uc_id,
            ects=occurrence_ects,
            url=response.url,
            hash='',
        )

    def extract_sigarra_uc_id(self, response):
        """Sigarra's stable course-unit id, from any pv_ucurr_id link."""
        for href in response.xpath(
                '//a[contains(@href, "pv_ucurr_id=")]/@href').extract():
            value = query_param(href, 'pv_ucurr_id')
            if value is None:
                continue
            try:
                return int(value)
            except ValueError:
                continue
        return None

    def extract_acronym(self, response):
        for label in ('Sigla', 'Acronym'):
            value = response.xpath(
                '//div[@id="conteudoinner"]/table[@class="formulario"][1]'
                '//td[starts-with(text(), "{}")]/following-sibling::td[1]/text()'.format(
                    label)).get()
            if value is not None:
                return clean_text(value)
        return None

    def extract_offerings(self, response, course_unit_id):
        """Rows of the 'Ciclos de Estudo/Cursos' table, for known courses.

        Columns: Sigla | Nº de Estudantes | Plano de Estudos |
        Anos Curriculares | Créditos UCN | Créditos ECTS | ...
        """
        table = response.xpath(
            '//h3[text()="Ciclos de Estudo/Cursos"]/following-sibling::table[1]')

        offerings = []
        for row in table.xpath('.//tr'):
            course_id = query_param(
                row.xpath('.//td[1]//a/@href').extract_first(), 'pv_curso_id')
            if course_id is None or int(course_id) not in self.known_course_ids:
                continue

            course_unit_year = parse_course_unit_year(
                row.xpath('string(.//td[4])').get())
            ects = parse_ects(row.xpath('string(.//td[6])').get())
            if course_unit_year is None or ects is None:
                self.logger.warning(
                    "Occurrence {}: course {} has no valid curricular year "
                    "or ects -- skipping its row".format(course_unit_id, course_id))
                continue

            offerings.append((int(course_id), course_unit_year, ects))
        return offerings

    def extract_responsible_course_id(self, response):
        href = response.xpath(
            '//td[starts-with(text(), "Curso/CE Responsável")]'
            '/following-sibling::td[1]//a/@href').extract_first()
        course_id = query_param(href, 'pv_curso_id')
        try:
            return int(course_id)
        except (TypeError, ValueError):
            return None
