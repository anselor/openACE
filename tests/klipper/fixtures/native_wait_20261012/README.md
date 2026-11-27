# Native thermal-wait source capsule

Unmodified official Klipper files retrieved 12 October 2026; exact URLs and
SHA-256 hashes are in manifest.json. Both retain upstream copyright and GPLv3
notices; openACE's root LICENSE supplies the same license text. No download is
needed to run these tests. Source URLs identify the retrieval endpoint; the
recorded content hashes identify the actual immutable evidence.

The tests execute native GCodeDispatch registration, extended parsing, mux
selection, GCodeCommand and PrinterHeaters leaves. They bridge the error base
to the composed emulator and retain emulated reactor, sensor, SD and motion
ports. This proves the captured source/API contract, not an installed fork,
physical temperature response or printer safety certification. Custom registered leaves retain original dispatch. Software mutation without
a Klipper restart is not a recovery scenario; no runtime source/compiler
fingerprint is required by this capsule.
