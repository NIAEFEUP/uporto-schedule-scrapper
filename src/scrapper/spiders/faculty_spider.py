import scrapy

from ..items import Faculty
from ..utils.normalize import clean_text


# The University of Porto schools, as published on the portal's "As
# Faculdades" page. Used when that page is unavailable: the escolas page
# redirects to www.up.pt, which has returned 503 for hours at a time, and
# a catalog crawl must not depend on it. The list changes rarely (new
# schools are added by law), so it is a safe fallback and the portal
# remains the primary source when it responds.
BUILTIN_FACULTIES = [
    ('faup', 'Faculdade de Arquitetura'),
    ('fbaup', 'Faculdade de Belas Artes'),
    ('fcup', 'Faculdade de Ciências'),
    ('fcnaup', 'Faculdade de Ciências da Nutrição e da Alimentação'),
    ('fadeup', 'Faculdade de Desporto'),
    ('fdup', 'Faculdade de Direito'),
    ('fep', 'FEP Faculdade de Economia e Gestão'),
    ('feup', 'Faculdade de Engenharia'),
    ('ffup', 'Faculdade de Farmácia'),
    ('flup', 'Faculdade de Letras'),
    ('fmup', 'Faculdade de Medicina'),
    ('fmdup', 'Faculdade de Medicina Dentária'),
    ('fpceup', 'Faculdade de Psicologia e de Ciências da Educação'),
    ('icbas', 'Instituto de Ciências Biomédicas Abel Salazar (ICBAS)'),
    ('esep', 'Escola Superior de Enfermagem'),
]


class FacultySpider(scrapy.Spider):
    name = "faculties"

    start_urls = [
        'https://sigarra.up.pt/up/pt/web_base.gera_pagina?p_pagina=escolas'
    ]

    faculty_special_cases = {
        "https://www.esenf.pt/pt/": "esep"
    }

    def extract_faculty_name(self, href):
        if href in self.faculty_special_cases:
            return self.faculty_special_cases[href]

        return href.split("/")[-2]

    def start_requests(self):
        for url in self.start_urls:
            yield scrapy.Request(
                url=url,
                callback=self.parse,
                errback=self.parse_fallback,
                # The portal has hung for minutes at a time; do not let a
                # dead dependency stall a multi-hour crawl.
                meta={'download_timeout': 30},
            )

    def parse_fallback(self, failure):
        self.logger.warning(
            "Faculties listing failed (%r) -- using the built-in list",
            failure.value)
        yield from self.builtin_faculties()

    def builtin_faculties(self):
        for acronym, name in BUILTIN_FACULTIES:
            yield Faculty(acronym=acronym, name=name)

    def parse(self, response):
        if response.status != 200:
            self.logger.warning(
                "Faculties listing returned HTTP %s -- using the built-in "
                "list", response.status)
            yield from self.builtin_faculties()
            return

        links = response.css('.component-margin.hot-links a')
        if not links:
            self.logger.warning(
                "Faculties listing has no entries -- using the built-in list")
            yield from self.builtin_faculties()
            return

        for facHtml in links:
            yield Faculty(
                acronym=clean_text(self.extract_faculty_name(
                    facHtml.css('::attr(href)').extract_first())),
                name=clean_text(facHtml.css('::text').extract_first()),
            )
