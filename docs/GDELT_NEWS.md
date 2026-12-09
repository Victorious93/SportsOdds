# GDELT DOC news discovery

GDELT is a candidate for the free news-discovery gap noted in Claude's #98 handoff. It does not replace official injury reports, confirm player identity or status, and cannot satisfy the Precision Engine's “news checked” requirement on its own. An empty, failed, or stale query is not evidence of absence.

- **Discovery host:** `https://api.gdeltproject.org/api/v2/doc/doc`, using the documented [DOC 2.0 ArtList mode](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/). Fixed seven-day window, NBA/NFL/MLB term, at most 20 hits, eight-second transport timeout, 256 KiB cap. Caller-provided host, arbitrary query operators, credentials and redirect following are not part of this adapter.
- **Attribution/docs:** [The GDELT Project](https://www.gdeltproject.org/) redirects to its main site; it is not an app data endpoint. [GDELT's published terms](https://www.gdeltproject.org/about.html) require attribution to GDELT and a link when using its released datasets. They do not grant rights to the underlying publishers' content. This adapter returns only HTTPS article links, publisher host, GDELT seen time and actual retrieval time. It does not keep titles, excerpts, images, article bodies, or raw feeds and must not be used to fetch arbitrary publisher URLs.
- **Timing:** `seendate` is GDELT's index/seen timestamp, not independently verified publication time. For any future archival use, actual retrieval is the evidence cutoff. Links are discovery leads, not eligibility evidence.
- **Current status:** no app autoload, provider activation, credential, store write, background fetch or Android work. A bounded public API probe returned HTTP 503 from this environment; fixture tests exercise the published response shape, not live success. No retries or production traffic.
- **Next:** confirm a live response, documented operating limits and rights for the exact metadata, then route any enablement through the existing server-owned per-session authorization, budget and pacing gates. Require independent evidence review before creating any news check. Keep all publishers' URLs out of automatic fetch paths.

## Preview a saved response offline

If an authorized environment already captured a response, inspect the links without turning the provider on:

```sh
python -m sportsodds.gdelt_news ./doc-response.json --retrieved-at '<actual-acquisition-time-with-offset>'
```

Use the capture time recorded at download, not the time the preview is run. The command reads at most 256 KiB plus one byte, prints only attributable discovery metadata, and exits nonzero without JSON on invalid input. It does not fetch anything, create a news check, or write to the database.

## Qualification boundary

A discovery run (even a successful empty result) is not a verified news check.
The Store preserves unreviewed empty checks for audit but excludes them from
qualification, including old checks that have no recorded evidence. A trusted
ingestion caller that has completed an independent review can record reviewed
items or an explicit, player-scoped no-material-news review with a short audit
note and source reference. This is a storage boundary, not a new intake route:
the GDELT adapter does not have permission to create either kind of evidence.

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
canonical player IDs to short operator-authored review notes. No headlines,
links or external publisher material are permitted in this input. The search
itself must not be substituted for independent review. Publication requires the grant and operator session to remain active at the write. A prior admission audit records permission to inspect the bytes, not permission to publish after consent is withdrawn. The publication time
controls visibility; the earlier review time controls freshness. An identical
payload cannot be recorded again under a different grant. Mobile replay shows
only the selected numeric check reference and time, never the review notes.
