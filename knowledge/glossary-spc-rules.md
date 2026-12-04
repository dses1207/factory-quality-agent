---
kind: glossary
plant: *
title: SPC rules used by the patrol (R1 R2 R3 R4 TREND OOS)
---
The patrol checks every new lot against fixed control limits with these rules.

- OOS: a lot mean or any single reading is outside the spec limits (USL or LSL). Product may be bad.
- R1: one lot mean is more than 3 sigma from the center line.
- R2: 2 of 3 consecutive lot means are more than 2 sigma from the center on the same side.
- R3: 4 of 5 consecutive lot means are more than 1 sigma from the center on the same side.
- R4: 8 consecutive lot means are on the same side of the center line.
- TREND: 6 consecutive lot means steadily increasing or decreasing.

R1 to R4 mean the process has changed even if product is still in spec. OOS means product is already out of spec.
Severity floor: OOS is always P1, R1 is at least P2, the others are at least P3.
