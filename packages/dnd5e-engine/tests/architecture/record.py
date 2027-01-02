"""Record today's numbers: ``python -m tests.architecture.record``."""

from __future__ import annotations

import sys

from tests.architecture.guards import Guard
from tests.architecture.ratchet import record


def main() -> None:
    risen = [line for guard in Guard for line in record(guard)]
    sys.stdout.write("".join(f"{line}\n" for line in risen))
    sys.stdout.write(f"recorded; {len(risen)} numbers rose\n")


if __name__ == "__main__":
    main()
