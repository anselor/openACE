"""Run the upstream ACEResearch V1 emulator and hand back its pty path.

Upstream: https://github.com/printers-for-people/ACEResearch, `emulator/main.py`, pinned at commit
`d7145cf57ede717a8d92506ea8acc05371e99e26`, vendored under `third_party/aceresearch/` (CC0; the bundled
mjson is under its own licence -- see THIRD_PARTY.md). It opens a pty and answers with FIXED status
replies: it is the V1 **baseline**, good for framing, CRC, correlation and malformed-frame behaviour, and
it simulates no state at all. openACE's own stateful V1 device (`ace1_device.py`) is a separate thing,
and the two are never cited as one body of evidence.

Two operational details of the upstream emulator shape this helper:

  * **Its endpoint is `$XDG_RUNTIME_DIR/KobraACESimulator`**, a fixed name in a shared directory. Two
    tests sharing it would answer each other's frames, so each run gets its own `XDG_RUNTIME_DIR`
    (a `tmp_path`), which isolates the endpoint without patching upstream.
  * **It has watchdog/restart behaviour**: the endpoint can be torn down and re-created underneath a
    connected host. The helper therefore re-resolves the symlink on every open rather than caching the
    pty path, and the reconnect test below is the one that proves openACE's session invalidation copes.

If the vendored tree is absent the tests skip with a reason naming it, rather than silently passing.
"""
import os
import subprocess
import time

ENDPOINT_NAME = "KobraACESimulator"
PINNED_COMMIT = "d7145cf57ede717a8d92506ea8acc05371e99e26"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VENDORED = os.path.join(REPO_ROOT, "third_party", "aceresearch", "emulator", "main.py")


REQUIRE_ENV = "OPENACE_REQUIRE_UPSTREAM_EMULATOR"


def available():
    return os.path.isfile(os.environ.get("OPENACE_ACERESEARCH_EMULATOR", VENDORED))


def required():
    """The gate REQUIRES the upstream baseline (R14).

    `make test` sets this, so once task 3 has vendored the emulator its absence is a failure rather than
    a skip: the V1 baseline is the only evidence openACE speaks V1 to something it did not write, and a
    silently skipped baseline is the same as not having one.
    """
    return os.environ.get(REQUIRE_ENV, "") not in ("", "0", "false")


def skip_reason():
    return ("the upstream ACEResearch V1 emulator is not vendored at %s (pin %s); set "
            "OPENACE_ACERESEARCH_EMULATOR to a checkout to run the upstream baseline tests"
            % (VENDORED, PINNED_COMMIT))


class UpstreamEmulator:
    """Context manager: starts the emulator in an isolated runtime dir, exposes `path`, always reaps it."""

    def __init__(self, runtime_dir, python=None, timeout_s=10.0):
        self.script = os.environ.get("OPENACE_ACERESEARCH_EMULATOR", VENDORED)
        self.runtime_dir = str(runtime_dir)
        self.python = python or os.environ.get("PYTHON", "python3")
        self.timeout_s = timeout_s
        self.process = None

    def __enter__(self):
        env = dict(os.environ)
        env["XDG_RUNTIME_DIR"] = self.runtime_dir          # isolates the fixed endpoint name per test
        os.makedirs(self.runtime_dir, exist_ok=True)
        self.process = subprocess.Popen([self.python, self.script], env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        deadline = time.time() + self.timeout_s
        while time.time() < deadline:
            if os.path.exists(self.endpoint):
                return self
            if self.process.poll() is not None:
                output = self.process.stdout.read().decode("utf-8", "replace")
                raise RuntimeError("the upstream emulator exited immediately: %s" % output)
            time.sleep(0.05)
        raise RuntimeError("the upstream emulator never created %s within %.0fs"
                           % (self.endpoint, self.timeout_s))

    def __exit__(self, *exc):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)

    @property
    def endpoint(self):
        return os.path.join(self.runtime_dir, ENDPOINT_NAME)

    @property
    def path(self):
        """Resolved on every access: the watchdog can re-create the endpoint under a live host."""
        return os.path.realpath(self.endpoint)
