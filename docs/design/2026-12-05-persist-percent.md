# PERSIST-01: a '%' in saved text (2026-12-05)

**Cause.** openACE saves its state document as one `save_variables` variable (`openace_state`).
Klipper's `save_variables` (the ZR-Ultra 1.1.12/1.1.13 copy is in `tests/fixtures/klipper/`) writes every
variable through a default `configparser.ConfigParser`, whose interpolation treats `%` as syntax:

- a lone `%` (`50% off`): `set()` raises, so the openACE save fails and nothing is written;
- `%%`: written, but read back as `%`; from then on every `SAVE_VARIABLE` of any variable (vendor
  `box_modify_t*` included) fails, because the in-memory value now holds a lone `%`;
- `%(x)s`: written, then the reload raises; the save reports failure and the next Klipper start fails
  with "Unable to parse existing variable file".

**Choice.** Fix it where openACE writes, not at every input. `to_document` encodes and `from_document`
decodes (`openace/model/persistence.py`): a string that contains `%`, or starts with the marker
`~openace-text~`, is saved as the marker followed by its JSON form with `%` written as `%`. Every
other string, dict key included, is saved unchanged, so the file stays readable and documents written
before the change load exactly as before. A marker string that is not valid JSON is kept as it is.
No feature-level bump: an older build would only show the encoded text. Any text, `50% off` included,
now saves and comes back identical (`tests/model/test_persistence_percent.py`, run against the real module).
