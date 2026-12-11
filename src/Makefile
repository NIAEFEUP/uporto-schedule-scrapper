.PHONY: all smoke clean
FILES = $(shell ls)

# faculties -> course listings -> course units -> scrape metadata
all: faculties courses course_units meta

faculties:
	scrapy crawl faculties

courses:
	scrapy crawl courses

course_units:
	scrapy crawl course_units

# Records scrape provenance (year, timestamp, schema version) in meta.
meta:
	python ./scrapper/meta.py

# Scoped crawl for development: FEUP's course listing and the FEUP trio
# (L.EIC, M.EIC, MESW -- the committed tts fixture's scope) only, so a
# change can be verified without a full crawl.
# Usage: make smoke COURSES=22841,10861
COURSES ?= 22841,22862,10861
smoke:
	scrapy crawl faculties
	scrapy crawl courses -a faculty=feup
	scrapy crawl course_units -a course_ids=$(COURSES)
	python ./scrapper/meta.py

dump:
	@echo "Dumping files..."
	python ./scripts/dump.py
	@echo "Completed!"

upload:
	@echo "Uploading files..."
	@python ./scripts/upload.py
	@echo "Upload completed!"

clean:
	@echo "Removing database.db"
	@rm ./scrapper/database/dbs/database.db
