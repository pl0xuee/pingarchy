"""Run the real backend daemon against fixtures, for tests/test_daemon_e2e.py.

    python3 -I -u tests/fake_daemon.py STATE_DIR FIXTURES_DIR [LOCK_WAIT_S]

The test-only parts (state dir, fake transport, lock wait) are passed to the
Daemon as arguments. backend/daemon.py itself reads none of them from the
environment.
"""

import os
import sys

_TESTS = os.path.dirname(os.path.realpath(__file__))
sys.path[:0] = [os.path.dirname(_TESTS), _TESTS]

from backend.daemon import Daemon  # noqa: E402
from fake import FakeTransport  # noqa: E402


def main() -> int:
    state, fixtures = sys.argv[1], sys.argv[2]
    lock_wait = float(sys.argv[3]) if len(sys.argv) > 3 else 4.0
    os.makedirs(state, mode=0o700, exist_ok=True)
    transport = FakeTransport.from_dir(fixtures, log_path=os.path.join(state, "fake-requests.log"))
    daemon = Daemon(state_path=state, transport=transport, token_provider=transport.token, lock_wait=lock_wait)
    daemon.log.warning("FAKE TRANSPORT ACTIVE (tests/fake_daemon.py)")
    return daemon.run()


if __name__ == "__main__":
    sys.exit(main())
