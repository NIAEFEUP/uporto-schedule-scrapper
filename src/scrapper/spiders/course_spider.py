import logging

import scrapy

from scrapper.settings import CONFIG, YEAR
from scrapper.utils.DateUtils import get_scrapper_year
from scrapper.utils import normalize
from scrapper.utils.normalize import clean_text, normalize_course_type, query_param

from ..items import Course, FacultyCourse
from ..database.Database import Database


class CourseSpider(scrapy.Spider):
    name = "courses"
    allowed_domains = ['sigarra.up.pt']

    # Optional dev filter, e.g.:
    #   scrapy crawl courses -a faculty=feup
    faculty = None

    def __init__(self, *args, **kwargs):
        super(CourseSpider, self).__init__(*args, **kwargs)
        self.year = self.get_year()
        # One course detail page per course, even when several faculties
        # offer it: FacultyCourse rows are emitted per faculty instead.
        self.seen_courses = set()
        logging.getLogger('scrapy').propagate = False

    def get_year(self):
        year = CONFIG.get(YEAR)
        if not year:
            return get_scrapper_year()
        return int(year)

    def start_requests(self):
        db = Database()
        db.cursor.execute("SELECT acronym FROM faculty")
        faculties = [row[0] for row in db.cursor.fetchall()]
        db.connection.close()

        if self.faculty:
            faculties = [f for f in faculties if f == self.faculty]
        if not faculties:
            self.log("No faculties found in the database -- "
                     "run 'scrapy crawl faculties' first.")
            return

        self.log("Crawling course listings for {} faculties x {} degree types (year {})".format(
            len(faculties), len(normalize.DEGREE_COURSE_TYPES), self.year))

        for faculty_id in faculties:
            # cur_inicio hard-404s on pv_ano_lectivo, but the per-type
            # listing accepts it, so the crawl supports past years too.
            for course_type in sorted(normalize.DEGREE_COURSE_TYPES):
                yield scrapy.Request(
                    url='https://sigarra.up.pt/{}/pt/cur_geral.cur_tipo_curso_view?pv_ano_lectivo={}&pv_origem=CUR&pv_tipo_sigla={}'.format(
                        faculty_id, self.year, course_type),
                    meta={'faculty_id': faculty_id},
                    callback=self.parse_course_index,
                )

    def parse_course_index(self, response):
        """Each faculty's per-type course listing (cur_tipo_curso_view).

        Joint degrees (e.g. PRODEB, shared between faculties) appear on
        every participating faculty's listing with the same pv_curso_id,
        so the union of these pages yields the FacultyCourse relation
        directly. Course links carry the pv_tipo_cur_sigla we filter on.
        """
        course_hrefs = response.xpath(
            '//a[contains(@href, "cur_geral.cur_view")]/@href').extract()

        for href in course_hrefs:
            course_id = query_param(href, 'pv_curso_id')
            course_type = normalize_course_type(
                query_param(href, 'pv_tipo_cur_sigla'))
            if course_id is None or course_type is None:
                # No id or a non-degree offering (FL, UFC, EA, ...):
                # not part of the catalog.
                continue
            course_id = int(course_id)

            yield FacultyCourse(
                faculty_id=response.meta['faculty_id'],
                course_id=course_id,
            )

            if course_id in self.seen_courses:
                continue
            self.seen_courses.add(course_id)

            yield scrapy.Request(
                url=response.urljoin(href),
                meta={
                    'faculty_id': response.meta['faculty_id'],
                    'course_id': course_id,
                    'course_type': course_type,
                },
                callback=self.parse_course,
            )

    def get_acronym(self, response):
        for label in ('Sigla', 'Acronym'):
            value = response.xpath(
                '//td[starts-with(text(), "{}")]/following-sibling::td[1]/text()'.format(
                    label)).get()
            if value is not None:
                return clean_text(value)
        return None

    def parse_course(self, response):
        # Some course pages just point to another one; nothing to scrape.
        if response.xpath('//*[@id="conteudoinner"]/div[1]/a').extract_first() is not None:
            return

        acronym = self.get_acronym(response)
        if not acronym:
            # Courses without an acronym are usually not available for
            # the current year.
            return

        name = clean_text(response.xpath(
            'string(//*[@id="conteudoinner"]/h1[2])').get())
        if not name:
            return

        yield Course(
            id=response.meta['course_id'],
            acronym=acronym,
            name=name,
            course_type=response.meta['course_type'],
            year=self.year,
            url=response.url,
        )
