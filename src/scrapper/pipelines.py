# -*- coding: utf-8 -*-

# Define here the item pipelines: one per scraped item type, each writing
# its rows with INSERT OR REPLACE so re-crawls are idempotent.
#
# Don't forget to add your pipeline to the ITEM_PIPELINES setting
# See: http://doc.scrapy.org/en/latest/topics/item-pipeline.html

from configparser import ConfigParser, ExtendedInterpolation

import sqlite3

from . import items
from .database.Database import Database
from tqdm import tqdm


class BasePipeline:
    def __init__(self):
        self.open_config()
        self.db = Database()
        # Tracks how many items were processed until now.
        self.counter = 0
        # Avoids the percentage bar being initalized twice.
        self.pbar_initialized = False
        # If false, the percentage bar is not displayed.
        self.pbar_activated = eval(self.config['pbar']['activate'])

    def open_config(self):
        """
        Reads and saves the configuration file.
        """
        config_file = "./config.ini"
        self.config = ConfigParser(interpolation=ExtendedInterpolation())
        self.config.read(config_file)

    def write(self, item, spider):
        """Write one row; returns False after logging and closing the
        crawl on failure.

        A dump with silently missing rows would abort the tts ingest, so
        a failed write stops the crawl instead of limping on. CloseSpider
        raised from a pipeline is only logged as an item_error in
        Scrapy 2.9, so the crawl is closed through the engine instead.
        """
        try:
            self.db.insert(self.table_name, item)
            return True
        except sqlite3.Error as e:
            spider.logger.error(
                "Write failed for %s %s :: %s -- stopping the crawl",
                self.table_name, dict(item), e)
            # Stopping the crawl does not make the scrapy command fail,
            # so leave the marker meta.py checks before stamping the run.
            self.db.mark_failed_write()
            spider.crawler.engine.close_spider(
                spider,
                'catalog write failed for {}'.format(self.table_name))
            return False

    def process_item(self, item, spider):
        self.process_pbar()
        self.write(item, spider)
        return item

    # -------------------------------------------------------------------------
    # Percentage bar
    # -------------------------------------------------------------------------

    def config_pbar(self):
        """
        Configures the porcentage bar and makes it visible. 
        The total number of elements is based on previous interactions. 
        Thus the 100% might not always mean that the program has enterily finished, 
        but it's actually really close to that. 
        """
        if not self.pbar_initialized:
            self.pbar = tqdm(total=self.expected_num)
            self.pbar_initialized = True

    def update_pbar(self):
        """
        Update the percentage bar by one.
        """
        self.pbar.update(1)

    def close_pbar(self):
        """
        Closes the percentage bar once if reaches to 100%. 
        """
        if self.counter == self.expected_num:
            self.pbar.close()

    def process_pbar(self):
        """
        This function configures the percentage bar if necessary,
        update the counter, update and close (if necessary) the percentage bar. 
        This the cycle a percentage bar in every pipeline. 
        """
        if self.pbar_activated:
            self.config_pbar()
            self.counter += 1
            self.update_pbar()
            self.close_pbar()

    # -------------------------------------------------------------------------
    # Pipelines
    # -------------------------------------------------------------------------


class FacultyPipeline(BasePipeline):
    def __init__(self):
        BasePipeline.__init__(self)
        self.expected_num = int(self.config['statistics']['num_faculties'])
        self.table_name = 'faculty'

    def process_item(self, item, spider):
        if isinstance(item, items.Faculty):
            super().process_item(item, spider)
        return item


class CoursePipeline(BasePipeline):
    def __init__(self):
        BasePipeline.__init__(self)
        self.expected_num = int(self.config['statistics']['num_courses'])
        self.table_name = 'course'

    def process_item(self, item, spider):
        if isinstance(item, items.Course):
            super().process_item(item, spider)
        return item


class FacultyCoursePipeline(BasePipeline):
    def __init__(self):
        BasePipeline.__init__(self)
        self.expected_num = int(
            self.config['statistics']['num_faculty_course'])
        self.table_name = 'faculty_course'

    def process_item(self, item, spider):
        if isinstance(item, items.FacultyCourse):
            super().process_item(item, spider)
        return item


class CourseUnitPipeline(BasePipeline):
    def __init__(self):
        BasePipeline.__init__(self)
        self.expected_num = int(self.config['statistics']['num_course_units'])
        self.table_name = 'course_unit'

    def process_item(self, item, spider):
        if isinstance(item, items.CourseUnit):
            self.process_pbar()
            if not self.write(item, spider):
                # The Occurrence for this (course, uc) pair must never be
                # written orphaned -- the tts ingest aborts on occurrences
                # without their unit -- so record the failure for the
                # occurrence pipeline to honor.
                failed = getattr(spider, 'failed_units', None)
                if failed is None:
                    failed = set()
                    spider.failed_units = failed
                failed.add((item['course_id'], item['sigarra_uc_id']))
        return item


class OccurrencePipeline(BasePipeline):
    def __init__(self):
        BasePipeline.__init__(self)
        self.expected_num = int(self.config['statistics']['num_occurrences'])
        self.table_name = 'occurrence'

    def process_item(self, item, spider):
        if isinstance(item, items.Occurrence):
            failed = getattr(spider, 'failed_units', None)
            if failed is not None and \
                    (item['course_id'], item['sigarra_uc_id']) in failed:
                # Its CourseUnit write failed: the pair stays out of the
                # dump together instead of leaving an orphan occurrence.
                spider.logger.error(
                    "Skipping occurrence %s/%s: its course unit failed to "
                    "write", item['id'], item['year'])
                return item
            self.process_pbar()
            self.write(item, spider)
        return item
