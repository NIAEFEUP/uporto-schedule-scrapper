.PHONY: all smoke clean faculties courses course_units meta

# Full crawl: always rebuild from scratch, so the dump reflects exactly
# the current scrape -- INSERT OR REPLACE never removes rows that
# disappeared from Sigarra. The stages run strictly in order (recipe
# lines are sequential even under `make -j`): clean -> faculties ->
# courses -> course_units -> meta, and meta refuses to stamp a crawl
# that failed to write or scraped nothing.
all:
	@$(MAKE) --no-print-directory clean
	@$(MAKE) --no-print-directory faculties
	@$(MAKE) --no-print-directory courses
	@$(MAKE) --no-print-directory course_units
	@$(MAKE) --no-print-directory meta

faculties:
	scrapy crawl faculties

courses:
	scrapy crawl courses

course_units:
	scrapy crawl course_units

# Records the scrape provenance (year, timestamp, schema version) in
# meta. Refuses to write anything when the last crawl failed a write
# (the .write_failed marker) or produced no occurrences: stale or
# partial data must not look freshly scraped.
meta:
	python ./scrapper/meta.py

# Scoped crawl for development: FEUP's listing and the FEUP trio (L.EIC,
# M.EIC, MESW -- the committed tts fixture's scope) only, so a change
# can be verified without a full (multi-hour) crawl. Rebuilds the
# database first, so the artifact is consistently the trio for the
# current year.
# Usage: make smoke COURSES=22841,22862,10861
COURSES ?= 22841,22862,10861
smoke:
	@$(MAKE) --no-print-directory clean
	@$(MAKE) --no-print-directory faculties
	scrapy crawl courses -a faculty=feup
	scrapy crawl course_units -a course_ids=$(COURSES)
	@$(MAKE) --no-print-directory meta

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
	@rm -f ./scrapper/database/dbs/database.db ./scrapper/database/dbs/.write_failed ./scrapper/database/dbs/.incomplete
