# OKF 0.3 support plan

LOKF 0.2 implements the OKF 0.2 trust and computation fields, plus typed
relations, RDF projection and domain-vocabulary validation. The upstream 0.3
review identified two changes to existing data interpretations and several
gaps between the authoring schema and ordinary OKF input. The following steps
target draft LOKF 0.3. [Reviewed specification](https://github.com/open-knowledge-format/open-knowledge-format/blob/527e81aff55992be21507e97004286789126f88c/SPEC.md)

| Step | Gap and implementation | Acceptance check |
| --- | --- | --- |
| 1. Read a bundle (§§3–4, 8–9, 11) | Discover typed Markdown, skip ancillary files and dot paths, enforce the bundle boundary, read YAML 1.2 core values and preserve extension keys. Normalize singleton lists and diagnose incomplete family entries. | Load and validate a plain 0.3 bundle with a README, custom type, nested extensions and reserved files. Preserve strict validation for declared LOKF and domain vocabularies. |
| 2. Derive trust (§5, §7) | Use dated verifications current at the last meaningful change. Compare freshness at UTC instants, preserve unknown statuses, and support team and producer-defined actor schemes. | Check older, equal and later verification times, date-only input, offsets, malformed expiry and unknown status in consumer summaries. |
| 3. Resolve graph targets (§§5.4, 6, 12) | Share file-relative and root-relative path lookup across consumers. Add edges from Markdown links and path fields to actual concepts. Project a deprecated concept’s scalar replacement path alongside LOKF’s typed replacement vocabulary. | Compare single-file, bundle RDF and graph exports. Exercise fragments, escaped filenames, explicit concept IRIs, assets, external targets and legacy bare paths. |
| 4. Describe computations (§10) | Require parameter names and types, support runtime-specific types and default omitted required flags to false. Locate a declared file or the first fence under a Computation heading. Surface the definition’s availability through the toolkit. | Exercise nested headings, unrelated fences, missing files, file precedence, and contracts without runtime or attester. |
| 5. Publish the profile in the repository | Update the normative spec, LinkML model, generated artifacts, reference bundle, starter bundle and authoring guides. Keep format and package versions on their independent tracks. | Regenerate twice, validate the example with SHACL, run the Python and site tests, and exercise the public CLI on a plain OKF bundle. |

### Migration

1. Add a leading slash to paths intended to start at the bundle root. For an
   older or unversioned bundle, a missing file-relative path may fall back to
   its old bundle-root location.
2. Advance `generated.at` on a meaningful edit. Keep old verifications for
   history and record a new verification after reviewing the edited content.
3. Use `status: deprecated` and `superseded_by` for a portable redirect to
   one replacement. Keep `isReplacedBy` for LOKF relations with several
   successors. Declare the new format versions in the root index after migration.

### Verification

- The CLI validated the upstream Appendix A bundle and converted it to RDF.
  As of 2026-07-01, all three concepts matched the upstream trust and freshness
  table, and the toolkit identified both computation definitions.
- The reference bundle passed schema, ID, reference, excerpt, resource and
  SHACL checks. Two consecutive builds produced identical generated artifacts.
- The Python suite passed 818 tests, with one skip and one expected failure.
  All 35 starter JavaScript tests passed. The documentation site built, and
  all three scaffold configurations passed their production build and output
  checks, including the domain-specific relation and subpath links.
