"""The Gated Community pilot: "Opcare Gardens", a fictional 300-villa compound used to test every product step.

Layout (deterministic for a given seed, so tests and demos always see the same community):

    six neighbourhoods (zones A-F) of 50 villas: large villas, standard villas, townhouses; some empty, some with a
    pool, an EV, a garden, or a hidden water leak
    clubhouse (gym, two pools, café), mosque, school
    gate 1 (main: 2 lanes in, 2 out, ANPR) and gate 2 (service: 1 in, 1 out)
    pump station PS-1: two 2,500 m3 ground tanks, three booster pumps on a VFD, chlorine and turbidity analysers
    sewage lift station SL-1: wet well, two pumps
    irrigation: 12 valve zones, 20 soil-moisture sensors
    electricity: 11 kV intake, substations SS-1 (T1) and SS-2 (T2), 1,500 kVA each; 6 neighbourhood feeders
    street lighting: 12 feeder pillars;  solar: 100 kWp on the clubhouse, 60 kWp on the school
    8 EV chargers (6 AC in the clubhouse car park, 2 DC at the commercial strip);  30 waste bins with fill sensors
    4 CCTV cameras;  perimeter fence in 8 intrusion zones
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

SITE = "gc"
NAME = "Opcare Gardens (pilot twin)"
TZ = "Africa/Cairo"
ZONES = ["a", "b", "c", "d", "e", "f"]
VILLAS_PER_ZONE = 50
T1_ZONES, T2_ZONES = ("a", "b", "c"), ("d", "e", "f")
PILLARS = 12
IRRIGATION_ZONES = 12
SOIL_SENSORS = 20
BINS = 30
PERIMETER_ZONES = 8
CAMERAS = [("cam-gate-1", "Gate 1 ANPR camera"), ("cam-gate-2", "Gate 2 camera"), ("cam-club", "Clubhouse entrance camera"),
           ("cam-fence-n", "North fence thermal camera")]
CHARGERS = [(f"ev-ac-{i}", f"CP-GC-AC-{i}", "1.6", 11.0) for i in range(1, 7)] + [(f"ev-dc-{i}", f"CP-GC-DC-{i}", "2.0.1", 50.0) for i in (1, 2)]
SOLAR = [("pv-club", "Clubhouse roof PV", 100.0), ("pv-school", "School roof PV", 60.0)]
PUMPS = 3


@dataclass
class Villa:
    id: str                 # "a001"
    zone: str
    plot: int
    kind: str               # large / standard / townhouse
    occupied: bool
    people: int
    pool: bool
    ev: bool
    garden: bool
    leak_lpm: float         # hidden leak (litres per minute), 0 for most
    base_kw: float
    ac_kw: float
    seed: int = field(default=0)

    @property
    def name(self) -> str:
        return f"Villa {self.zone.upper()}-{self.plot:03d}"


@dataclass
class Community:
    villas: list[Villa]

    def zone(self, z: str) -> list[Villa]:
        return [v for v in self.villas if v.zone == z]


def build(seed: int = 7) -> Community:
    rnd = random.Random(seed)
    villas = []
    for z in ZONES:
        for n in range(1, VILLAS_PER_ZONE + 1):
            r = rnd.random()
            kind = "large" if r < 0.25 else "standard" if r < 0.75 else "townhouse"
            occupied = rnd.random() > 0.08
            people = rnd.choice([2, 3, 4, 4, 5, 5, 6, 7]) if occupied else 0
            size = {"large": 1.4, "standard": 1.0, "townhouse": 0.7}[kind]
            villas.append(Villa(
                id=f"{z}{n:03d}", zone=z, plot=n, kind=kind, occupied=occupied, people=people,
                pool=occupied and kind == "large" and rnd.random() < 0.7, ev=occupied and rnd.random() < 0.15,
                garden=kind != "townhouse", leak_lpm=round(rnd.uniform(0.3, 1.5), 2) if rnd.random() < 0.04 else 0.0,
                base_kw=round(rnd.uniform(0.25, 0.45) * size * (1 if occupied else 0.3), 3),
                ac_kw=round(rnd.uniform(3.5, 6.0) * size, 2) if occupied else 0.0, seed=rnd.randrange(1 << 30)))
    return Community(villas)


if __name__ == "__main__":
    c = build()
    print(f"{len(c.villas)} villas: {sum(v.occupied for v in c.villas)} occupied, {sum(v.pool for v in c.villas)} pools, "
          f"{sum(v.ev for v in c.villas)} EVs, {sum(v.leak_lpm > 0 for v in c.villas)} hidden leaks")
