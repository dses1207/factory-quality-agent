"""python -m quality_api seed | simulate <normal|drift|oos>

Stands in for the factory: seed creates history, simulate produces new lots.
"""

from __future__ import annotations

import os
import sys

from . import data


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    conn = data.connect(os.environ.get("QUALITY_DB", "data/quality.db"))
    if argv[:1] == ["seed"]:
        data.seed(conn)
        print(f"seeded {data.HISTORY_LOTS} lots on each of {len(data.MACHINES)} machines")
    elif argv[:1] == ["simulate"] and len(argv) == 2:
        if not conn.execute("SELECT 1 FROM control_limits LIMIT 1").fetchone():
            data.seed(conn)
        lots = data.simulate(conn, argv[1])
        print(f"new lots: {', '.join(lots)}")
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    main()
