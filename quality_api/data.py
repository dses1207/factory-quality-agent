"""Synthetic measurement data for the demo Quality API.

Two plants, four machines, three measured items. Each lot is a subgroup of 5 readings.
Nothing here comes from a real factory: values are drawn from fixed seeds so runs are reproducible.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import datetime, timedelta, timezone

from spc.rules import control_limits

SUBGROUP = 5
BASELINE_LOTS = 25
HISTORY_LOTS = 40
START = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
STEP = timedelta(hours=3)

# item -> (target, sigma of readings, lsl, usl)
ITEMS = {
    "copper_thickness_um": (25.0, 0.8, 20.0, 30.0),
    "impedance_ohm": (50.0, 1.0, 45.0, 55.0),
    "dielectric_thickness_um": (100.0, 1.5, 92.0, 108.0),
}

MACHINES = {
    "A-PLT-01": ("A", "plating", ["copper_thickness_um"]),
    "A-PLT-02": ("A", "plating", ["copper_thickness_um"]),
    "B-LAM-01": ("B", "lamination", ["impedance_ohm", "dielectric_thickness_um"]),
    "B-LAM-02": ("B", "lamination", ["impedance_ohm", "dielectric_thickness_um"]),
}

PRODUCTS = ["PN-1001", "PN-1002"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS lots (
  lot_id TEXT PRIMARY KEY, plant TEXT, machine TEXT, process TEXT, product TEXT, measured_at TEXT, seq INTEGER
);
CREATE TABLE IF NOT EXISTS measurements (
  id INTEGER PRIMARY KEY AUTOINCREMENT, lot_id TEXT, item TEXT, readings TEXT,
  mean REAL, min REAL, max REAL
);
CREATE TABLE IF NOT EXISTS control_limits (
  machine TEXT, item TEXT, center REAL, ucl REAL, lcl REAL, usl REAL, lsl REAL, PRIMARY KEY (machine, item)
);
"""


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _next_seq(conn: sqlite3.Connection, machine: str) -> int:
    row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM lots WHERE machine = ?", (machine,)).fetchone()
    return row[0] + 1


def _insert_lot(conn, machine: str, shifts: dict[str, float], rng: random.Random) -> str:
    plant, process, items = MACHINES[machine]
    seq = _next_seq(conn, machine)
    lot_id = f"L{machine.replace('-', '')}{seq:04d}"
    measured_at = (START + STEP * seq).isoformat().replace("+00:00", "Z")
    conn.execute(
        "INSERT INTO lots VALUES (?,?,?,?,?,?,?)",
        (lot_id, plant, machine, process, PRODUCTS[seq % 2], measured_at, seq),
    )
    for item in items:
        target, sigma, _, _ = ITEMS[item]
        center = target + shifts.get(item, 0.0)
        readings = [round(rng.gauss(center, sigma), 3) for _ in range(SUBGROUP)]
        conn.execute(
            "INSERT INTO measurements (lot_id, item, readings, mean, min, max) VALUES (?,?,?,?,?,?)",
            (lot_id, item, ",".join(map(str, readings)), round(sum(readings) / SUBGROUP, 3), min(readings), max(readings)),
        )
    return lot_id


def seed(conn: sqlite3.Connection) -> None:
    """Reset the database and create a stable history plus fixed control limits."""
    conn.executescript("DELETE FROM lots; DELETE FROM measurements; DELETE FROM control_limits;")
    for i, machine in enumerate(MACHINES):
        rng = random.Random(1000 + i)
        for _ in range(HISTORY_LOTS):
            _insert_lot(conn, machine, {}, rng)
        for item in MACHINES[machine][2]:
            rows = conn.execute(
                "SELECT m.mean FROM measurements m JOIN lots l USING (lot_id) "
                "WHERE l.machine = ? AND m.item = ? ORDER BY l.seq LIMIT ?",
                (machine, item, BASELINE_LOTS),
            ).fetchall()
            _, _, lsl, usl = ITEMS[item]
            lim = control_limits([r[0] for r in rows], usl=usl, lsl=lsl)
            conn.execute(
                "INSERT INTO control_limits VALUES (?,?,?,?,?,?,?)",
                (machine, item, round(lim.center, 3), round(lim.ucl, 3), round(lim.lcl, 3), usl, lsl),
            )
    conn.commit()


def simulate(conn: sqlite3.Connection, scenario: str, seed_value: int = 7) -> list[str]:
    """Append new lots. Scenarios:

    - normal: 3 in-control lots on every machine
    - drift:  B-LAM-02 impedance creeps up over 8 lots while dielectric thickness thins
              (a resin / prepreg problem pattern)
    - oos:    one A-PLT-01 lot with copper far below the lower spec limit
    - gauge:  one B-LAM-01 lot with impedance jumped beyond 3 sigma while dielectric thickness
              did not move (points at the TDR gauge, not the material)
    - copper_high: one A-PLT-02 lot with copper above the upper spec limit (no past case matches)
    - weak:   A-PLT-02 copper sits slightly high for 8 lots; only the weak rules fire
    """
    rng = random.Random(seed_value)
    new: list[str] = []
    if scenario == "normal":
        for machine in MACHINES:
            for _ in range(3):
                new.append(_insert_lot(conn, machine, {}, rng))
    elif scenario == "drift":
        for k in range(1, 9):
            new.append(_insert_lot(conn, "B-LAM-02", {"impedance_ohm": 0.35 * k, "dielectric_thickness_um": -0.5 * k}, rng))
    elif scenario == "oos":
        new.append(_insert_lot(conn, "A-PLT-01", {"copper_thickness_um": -6.5}, rng))
    elif scenario == "gauge":
        new.append(_insert_lot(conn, "B-LAM-01", {"impedance_ohm": 2.2}, rng))
    elif scenario == "copper_high":
        new.append(_insert_lot(conn, "A-PLT-02", {"copper_thickness_um": 6.5}, rng))
    elif scenario == "weak":
        for _ in range(8):
            new.append(_insert_lot(conn, "A-PLT-02", {"copper_thickness_um": 0.5}, rng))
    else:
        raise ValueError(f"unknown scenario: {scenario}")
    conn.commit()
    return new
