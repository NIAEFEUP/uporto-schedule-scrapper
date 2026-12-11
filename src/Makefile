.PHONY: all smoke clean

# Full crawl: always rebuild from scratch, so the dump reflects exactly
# the current scrape -- INSERT OR REPLACE never removes rows that
# disappeared from Sigarra.
all: clean faculties courses course_units meta

faculties:
	scrapy crawl faculties

courses:
	scrapy crawl courses

course_units:
	scrapy crawl course_units

# Records the scrape provenance (year, timestamp, schema version) in
# meta. Refuses to write anything when the crawl produced no
# occurrences: stale data must not look freshly scraped.
meta:
	python ./scrapper/meta.py

# Scoped crawl for development: FEUP's listing and the FEUP trio (L.EIC,
# M.EIC, MESW -- the committed tts fixture's scope) only, so a change
# can be verified without a full (multi-hour) crawl. Rebuilds the
# database first, so the artifact is consistently the trio for the
# current year.
# Usage: make smoke COURSES=22841,22862,10861
COURSES ?= 22841,22862,10861
smoke: clean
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
	@rm -f ./scrapper/database/dbs/database.db
