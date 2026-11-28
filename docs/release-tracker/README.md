# openACE release tracker

Run `python3 -m http.server 8766 --bind 127.0.0.1 --directory docs/release-tracker` from the repository root. Open <http://localhost:8766/>.

Update `status.json` after a meaningful result. Use `working` for active work, `verify` for behavior awaiting qualification, `todo` for unfinished fixes or engineering, and `done` for the demonstrated scope only. Update the timestamp and cite concrete evidence. A green emulator result must not close a physical acceptance task. Put printer observations in the record only after a separate deliberate check. The board itself is read-only and serves only this directory.

Use focused regression and related tests for individual fixes. Collect changes into a
qualification batch, then run the full upstream-emulator suite once for that exact
batch and group its printer deployment and hardware checks. Record which changes
and paired WM+ build each result covers.
