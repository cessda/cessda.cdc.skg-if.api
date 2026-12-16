CESSDA SKG-IF API Changelog
===========================

## 0.4.0 - 2026-12-17

### Added

- EU Horizon Europe funding acknowledgement to the landing and accessibility page footers

### Fixed

- Return identifier schemes in lowercase, including nested identifiers, for SKG-IF vocabulary compatibility
- Prevent distinct grants, topics and agents in the same response from sharing an on-the-fly (`otf___`) local identifier
- Prevent duplicate related publication products when citations with and without an identifier resolve to the same local identifier
- Match non-ASCII names in name filters, and stop names without Latin letters from matching every product or agent
- Validate the downloaded data access mappings and load them once at startup
- Vocabulary fetch timeouts now fall back to cached data, or empty data when no cache is available
- Prevent concurrent workers from corrupting vocabulary cache and access mapping files
- Percent-encode reserved characters in MongoDB credentials
- Schedule index rebuilds correctly across daylight saving time changes

## 0.3.0 - 2026-11-04

### Added

- Related publications as products
- Persons and organisations endpoints
- Support for more filters
- Links to ELSST and CVS to SKG-IF Topic mappings
- More tests

### Changed

- The base in JSON-LD to have a registered w3id.org namespace
- Studies to have w3id.org URL as the local identifier
- Updated static OpenAPI document to use the latest SKG-IF API version
- Updated default ELSST version to 7
- Improved landing page

### Fixed

- Aligned responses with status code 404 with updated SKG-IF OpenAPI documentation
- Various minor issues

## 0.2.0 - 2026-06-12

### Added

- Cache file for results from CESSDA Topic Classification CV API
- Link to mapping of CDC DDI 2.5 to SKG-IF

### Changed

- FastAPI to set up MongoDB client for the lifespan of app
- Local identifiers have resolvable URI if possible, e.g. ORCID or ROR
- Query parameters page and page_size to always be shown in URL
- OpenAPI documentation to also show information about endpoints that have not been implemented yet

### Fixed

- Function to wrap meta and results as JSON-LD fixed to not add extraneous List
- "Try it out" in OpenAPI documentation to query the implemented endpoints instead of hardcoded example server

## 0.1.0 - 2025-12-01

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.17572658.svg)](https://doi.org/10.5281/zenodo.17572658)

### Migration Notes

* Products endpoint with some of the filters available
