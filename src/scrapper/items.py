# -*- coding: utf-8 -*-

# Define here the models for the scraped items
#
# They mirror the tts university-catalog contract (NIAEFEUP/tts#1007):
# one row per Faculty, Course and faculty-course link, one CourseUnit per
# (course, Sigarra UC id) and one Occurrence per (occurrence, year).

import scrapy


class Faculty(scrapy.Item):
    acronym = scrapy.Field()
    name = scrapy.Field()


class Course(scrapy.Item):
    id = scrapy.Field()
    acronym = scrapy.Field()
    name = scrapy.Field()
    course_type = scrapy.Field()
    year = scrapy.Field()
    url = scrapy.Field()


class FacultyCourse(scrapy.Item):
    faculty_id = scrapy.Field()
    course_id = scrapy.Field()


class CourseUnit(scrapy.Item):
    course_id = scrapy.Field()
    sigarra_uc_id = scrapy.Field()
    acronym = scrapy.Field()
    name = scrapy.Field()
    semester = scrapy.Field()
    course_unit_year = scrapy.Field()


class Occurrence(scrapy.Item):
    id = scrapy.Field()
    year = scrapy.Field()
    course_id = scrapy.Field()
    sigarra_uc_id = scrapy.Field()
    ects = scrapy.Field()
    url = scrapy.Field()
    hash = scrapy.Field()
