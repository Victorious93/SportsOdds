# GDELT DOC news discovery

GDELT is a candidate for the free news-discovery gap noted in Claude's #98 handoff. It does not replace official injury reports, confirm player identity or status, and cannot satisfy the Precision Engine's “news checked” requirement on its own. An empty, failed, or stale query is not evidence of absence.

- **Discovery host:** `https://api.gdeltproject.org/api/v2/doc/doc`, using the documented [DOC 2.0 ArtList mode](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/). Fixed seven-day window, NBA/NFL/MLB term, at most 20 hits, eight-second transport timeout, 256 KiB cap. Caller-provided host, arbitrary query operators, credentials and redirect following are not part of this adapter.
- **Attribution/docs:** [The GDELT Project](https://www.gdeltproject.org/) redirects to its main site; it is not an app data endpoint. [GDELT's published terms](https://www.gdeltproject.org/about.html) require attribution to GDELT and a link when using its released datasets. They do not grant rights to the underlying publishers' content. This adapter returns only HTTPS article links, publisher host, GDELT seen time and actual retrieval time. It does not keep titles, excerpts, images, article bodies, or raw feeds and must not be used to fetch arbitrary publisher URLs.
- **Timing:** `seendate` is GDELT's index/seen timestamp, not independently verified publication time. For any future archival use, actual retrieval is the evidence cutoff. Links are discovery leads, not eligibility evidence.
- **Current status:** no app autoload, provider activation, credential, store write, background fetch or Android work. A bounded public API probe returned HTTP 503 from this environment; fixture tests exercise the published response shape, not live success. No retries or production traffic.
- **Next:** confirm a live response, documented operating limits and rights for the exact metadata, then route any enablement through the existing server-owned per-session authorization, budget and pacing gates. Require independent evidence review before creating any news check. Keep all publishers' URLs out of automatic fetch paths.

## Source and rights decision (Dec 11, 2026)

The [official GDELT terms](https://gdeltproject.org/about.html#termsofuse) permit use and redistribution of released GDELT datasets with citation and a link to [The GDELT Project](https://www.gdeltproject.org/). That resolves the general dataset-terms question in [#99](https://github.com/Victorious93/SportsOdds/issues/99); it does not establish a license from third-party publishers, nor does it say that every field of a DOC query response is a separately licensed dataset. The engineering decision is to keep DOC discovery preview-only and not persist its responses.

| Exact surface | What is documented | SportsOdds decision |
| --- | --- | --- |
| [DOC 2.0 ArticleList](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/) | Search result list with publisher links and titles. Results depend on the query and output limit. | Keep the existing offline URL/host/seen-time preview. No raw retention or automatic publisher requests. A missing match is not a completed review. |
| [GDELT Article List dataset (GAL)](https://blog.gdeltproject.org/announcing-the-gdelt-article-list-rss-feed/) | A named released dataset; its RSS feed is described as appropriate for mirroring discovery. The dataset can contain duplicate URLs, and its date may be first-seen rather than publication. | Candidate for a separately approved, attributed link-index experiment only. No implementation or new network access. If revisited, limit scope to URL/host and actual acquisition time; exclude titles, descriptions, author, logos, images, and publisher content. Do not treat its date field as verified publication or availability. |
| Independent, player-scoped review | An operator must establish source rights, coverage, and a timely review separately from discovery. | Use the existing offline approval and publication boundary for licensed evidence; otherwise the news gate remains unmet. |

**Decision (2026-12-15, delegated by the owner).** No free NFL news source with storage rights for headlines or article text has been found, so automated news stays off. GDELT stays discovery-only and stores nothing. A news check can still be recorded through the existing owner-reviewed import (`news_review_import`), and without one the research rule keeps failing closed with "news check missing or stale". This is revisited only if a free source publishes terms that allow storing and displaying its items.

This is a source assessment, not a live API test, a provider activation, or a finding that free storage rights for verified sports news have been secured. No changes to qualification, scope, or evidence ingestion.

## Preview a saved response offline

If an authorized environment already captured a response, inspect the links without turning the provider on:

```sh
python -m sportsodds.gdelt_news ./doc-response.json --retrieved-at '<actual-acquisition-time-with-offset>'
```

Use the capture time recorded at download, not the time the preview is run. Enter a full ISO 8601 timestamp with seconds and a UTC offset (or Z); fractional seconds must fit exactly in six digits or fewer. The command accepts only a regular saved UTF-8 JSON file without duplicate fields, reads at most 256 KiB plus one byte, prints only attributable discovery metadata, and exits nonzero without JSON on invalid input. It does not fetch anything, create a news check, or write to the database.

## Qualification boundary

A discovery run (even a successful empty result) is not a verified news check.
The Store preserves unreviewed empty checks for audit but excludes them from
qualification, including old checks that have no recorded evidence. A trusted
ingestion caller that has completed an independent review can record reviewed
items or an explicit, player-scoped no-material-news review with a short audit
note and source reference. This is a storage boundary, not a new intake route:
the GDELT adapter does not have permission to create either kind of evidence.

The reserved `gdelt-discovery` source can only represent an empty audit marker
with no article, review note or review time. No DOC response is stored. If a
restored snapshot mislabels a selected review as coming from that discovery
source, strict replay refuses the report instead of citing it or substituting
an older review.

### Publish an independent review offline

The server-only `NewsReviewPublisher` accepts bytes already approved through
`ArtifactAdmission` for the authenticated operator's session in that tenant's
dedicated store. Approval must independently verify rights, reviewer, coverage
interval and the digest of the exact bytes. It uses source ID
`operator-reviewed-news` and purpose `reviewed-empty-news`. GDELT's discovery
response, including an empty result, is never valid input. No new endpoint,
credential, provider enrollment or automatic approval is introduced.

The JSON is version 1 and contains only `version`, timezone-aware `reviewed_at`
within the approved coverage interval, and a nonempty `players` map from
canonical player IDs to short operator-authored review notes. Use
`YYYY-MM-DDTHH:MM:SS[.ffffff]` followed by `Z` or a numeric `±HH:MM`
offset; fractional seconds, if supplied, must have one to six digits.
Timestamps are refused rather than rounded into an approved window. No headlines,
links or external publisher material are permitted in this input. The search
itself must not be substituted for independent review. Publication requires the grant and operator session to remain active at the write. A prior admission audit records permission to inspect the bytes, not permission to publish after consent is withdrawn. The publisher rereads the matching allowed admission audit in the write transaction and requires request time ≤ byte admission time ≤ publication time < grant expiry (compared in UTC, including a repeated local hour). Publication time controls visibility; the earlier review time controls freshness. A stored
operator review without its explicit review timestamp is rejected rather than
treated as fresh at publication. An identical payload cannot be recorded again under a different grant. Mobile replay shows
only the selected numeric check reference and time, never the review notes.
