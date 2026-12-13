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
        # Courses whose detail page has been scheduled: one detail
        # request per course, whichever faculty listing saw it first.
        self.claimed_courses = set()
        # Courses whose detail page resolved: a later faculty listing
        # emits its FacultyCourse link directly.
        self.resolved_courses = set()
        # Faculty links per course, held back until the course detail
        # resolves. An orphan faculty_course row (no matching course row)
        # would abort the tts ingest, so links are only written once the
        # course exists. Every discovered link survives failed attempts:
        # links are real offerings whether or not their own detail
        # context managed to parse the course page.
        self.pending_links = {}
        # Faculty contexts whose detail request was already attempted per
        # course, so a failing context is never retried in a loop.
        self.attempted = {}
        logging.getLogger('scrapy').propagate = False

    def get_year(self):
        year = CONFIG.get(YEAR)
        if not year:
            return get_scrapper_year()
        return int(year)

    def start_requests(self):
        db = Database()
        # The object is kept for closed(), which needs only
        # database_file_path; the connection is closed after the SELECT.
        self.db = db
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

            if course_id in self.resolved_courses:
                # The course already resolved through another faculty's
                # listing; writes are idempotent (INSERT OR REPLACE).
                yield FacultyCourse(
                    faculty_id=response.meta['faculty_id'],
                    course_id=course_id,
                )
                continue

            # Store the absolute URL: the retry in parse_course uses it
            # directly, because joining a relative listing href there
            # would resolve it against the failed detail page -- the
            # wrong faculty context.
            self.pending_links.setdefault(course_id, {})[
                response.meta['faculty_id']] = (
                    response.urljoin(href), course_type)

            if course_id in self.claimed_courses:
                continue
            self.claimed_courses.add(course_id)
            self.attempted.setdefault(course_id, set()).add(
                response.meta['faculty_id'])

            yield scrapy.Request(
                url=response.urljoin(href),
                meta={
                    'faculty_id': response.meta['faculty_id'],
                    'course_id': course_id,
                    'course_type': course_type,
                },
                callback=self.parse_course,
                errback=self.errback_course,
            )

    def get_acronym(self, response):
        for label in ('Sigla', 'Acronym'):
            value = response.xpath(
                '//td[starts-with(text(), "{}")]/following-sibling::td[1]/text()'.format(
                    label)).get()
            if value is not None:
                return clean_text(value)
        return None

    def errback_course(self, failure):
        """A course-detail request exhausted its retries.

        No response will reach parse_course, so the claim must be
        released here too -- otherwise the course stays claimed and no
        later faculty context can recover it.
        """
        meta = getattr(failure.request, 'meta', {})
        course_id = meta.get('course_id')
        faculty_id = meta.get('faculty_id')
        if course_id is None:
            return
        self.logger.warning(
            "Course %s detail download failed under %s: %r",
            course_id, faculty_id, failure.value)
        yield from self.retry_course(course_id, faculty_id)

    def retry_course(self, course_id, faculty_id):
        """Schedule the next untried faculty context for a failed course.

        Yields the retry request, or nothing when no untried context is
        available yet: a later faculty listing can still claim the course
        (the claim was discarded by the caller), and closed() reports the
        course if none ever does.
        """
        self.claimed_courses.discard(course_id)
        links = self.pending_links.get(course_id, {})
        tried = self.attempted.setdefault(course_id, set())
        for other_faculty_id, (other_url, other_type) in links.items():
            if other_faculty_id == faculty_id or other_faculty_id in tried:
                continue
            self.claimed_courses.add(course_id)
            tried.add(other_faculty_id)
            self.logger.warning(
                "Course %s did not resolve under %s -- retrying under %s",
                course_id, faculty_id, other_faculty_id)
            yield scrapy.Request(
                url=other_url,
                meta={
                    'faculty_id': other_faculty_id,
                    'course_id': course_id,
                    'course_type': other_type,
                },
                callback=self.parse_course,
                errback=self.errback_course,
            )
            return
        self.logger.warning(
            "Course %s did not resolve under %s -- links held back "
            "until another faculty context resolves it",
            course_id, faculty_id)

    def parse_course(self, response):
        course = self.parse_course_page(response)
        course_id = response.meta['course_id']
        faculty_id = response.meta['faculty_id']

        if course is None:
            # The page redirects, or carries no acronym or no name. The
            # discovered links stay in pending_links: an orphan
            # faculty_course row would abort the tts ingest, so links are
            # only written if some faculty context resolves the course.
            yield from self.retry_course(course_id, faculty_id)
            return

        yield course

        self.resolved_courses.add(course_id)
        # The course now exists: every participating faculty's link is a
        # real offering, so write them all -- including contexts whose own
        # detail attempt failed.
        for link_faculty_id in self.pending_links.get(course_id, {}):
            yield FacultyCourse(
                faculty_id=link_faculty_id,
                course_id=course_id,
            )
        self.pending_links.pop(course_id, None)

    def closed(self, reason):
        """After the crawl: record every course that never resolved.

        Their faculty links were held back, so the dump silently lacks
        those courses -- meta.py refuses to stamp the run until the
        operator inspects and clears the marker.
        """
        db = getattr(self, 'db', None)
        if db is None:
            return
        for course_id, links in self.pending_links.items():
            db.mark_incomplete(
                "course {} never resolved (held-back faculty links: {})"
                .format(course_id, ', '.join(sorted(links)) or 'none'))

    def parse_course_page(self, response):
        """Extract the Course from a cur_view page, or None when the page
        does not describe a usable course."""
        # Some course pages just point to another one; nothing to scrape.
        if response.xpath('//*[@id="conteudoinner"]/div[1]/a').extract_first() is not None:
            return None

        acronym = self.get_acronym(response)
        if not acronym:
            # Courses without an acronym are usually not available for
            # the current year.
            return None

        name = clean_text(response.xpath(
            'string(//*[@id="conteudoinner"]/h1[2])').get())
        if not name:
            return None

        return Course(
            id=response.meta['course_id'],
            acronym=acronym,
            name=name,
            course_type=response.meta['course_type'],
            year=self.year,
            url=response.url,
        )
