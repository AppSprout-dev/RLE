"""In-memory stand-in for RIMAPI so harnesses can be exercised without RimWorld.

Used by ``--smoke-test`` in the CLIs and by external harness packages' test
suites (``rle.testing.run_harness_smoke``). Default ``MockRimAPI()`` is
stateless (plumbing only). Pass ``stateful=True`` to run a deterministic
colony simulator that mutates zones, work priorities, research targets,
orders, tick counters, and scheduled incidents with a canonical per-tick
SHA-256 ``state_hash``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import random
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from rle.rimapi.client import RimAPIClient

MOCK_ROUTES: dict[str, dict[str, Any] | list[Any]] = {
    "/api/v1/colonists": [
        {
            "colonist_id": "col_01", "name": "Tynan", "health": 0.95,
            "mood": 0.72, "skills": {"shooting": 8, "construction": 5,
            "cooking": 3, "mining": 6, "intellectual": 4},
            "traits": ["industrious"], "current_job": "mining",
            "is_drafted": False, "needs": {"food": 0.6, "rest": 0.8},
            "injuries": [], "position": [42, 18],
        },
        {
            "colonist_id": "col_02", "name": "Cassandra", "health": 0.88,
            "mood": 0.65, "skills": {"shooting": 3, "construction": 7,
            "cooking": 6, "growing": 8, "intellectual": 6},
            "traits": ["kind"], "current_job": "growing",
            "is_drafted": False, "needs": {"food": 0.5, "rest": 0.7},
            "injuries": [], "position": [30, 22],
        },
        {
            "colonist_id": "col_03", "name": "Randy", "health": 0.92,
            "mood": 0.58, "skills": {"shooting": 10, "melee": 7,
            "construction": 3, "cooking": 2},
            "traits": ["tough", "brawler"], "current_job": None,
            "is_drafted": False, "needs": {"food": 0.4, "rest": 0.6},
            "injuries": [], "position": [50, 10],
        },
    ],
    "/api/v1/resources/summary?map_id=0": {
        "total_items": 800, "total_market_value": 8000.0,
        "critical_resources": {
            "food_summary": {"food_total": 85},
            "medicine_total": 5, "weapon_count": 2,
        },
    },
    "/api/v1/map/buildings?map_id=0": [
        {"id": "s_01", "def_name": "Wall", "position": {"x": 10, "y": 0, "z": 10},
         "hit_points": 300.0, "max_hit_points": 300.0},
    ],
    "/api/v1/research/summary": {
        "current_project": "electricity", "progress": 0.45,
        "completed": ["stonecutting"], "available": ["electricity", "battery", "smithing"],
    },
    "/api/v1/work-list": {
        "work": [
            "Firefighter", "Patient", "Doctor", "Growing", "Mining",
            "Research", "Hauling", "Construction", "Cooking",
        ],
    },
    "/api/v1/incidents?map_id=0": {"incidents": []},
    "/api/v1/game/state": {
        "name": "New Hope", "wealth": 8000.0, "day": 5, "tick": 300000,
        "population": 3, "mood_average": 0.65, "food_days": 7.0,
    },
    "/api/v1/map/weather?map_id=0": {
        "weather": "clear", "temperature": 22.0,
    },
    "/api/v1/map/zones?map_id=0": [],
    "/api/v1/map/rooms?map_id=0": [],
    "/api/v1/map/ore?map_id=0": [],
    "/api/v1/map/farm/summary?map_id=0": {
        "total_growing_zones": 0, "planted_cells": 0,
        "harvestable_cells": 0, "crops": {},
    },
    "/api/v1/map/terrain?map_id=0": {
        "width": 10, "height": 10,
        "palette": ["Soil", "WaterMovingShallow", "SoilRich", "Granite_Rough"],
        "grid": [100, 0],
        "floor_palette": [], "floor_grid": [100, 0],
    },
    "/api/v1/resources/stored?map_id=0": {
        "Resources": [
            {"def_name": "WoodLog", "stack_count": 200},
            {"def_name": "Steel", "stack_count": 100},
            {"def_name": "ComponentIndustrial", "stack_count": 10},
        ],
    },
    "/api/v1/map/power/info?map_id=0": {
        "current_power": 0.0,
        "total_consumption": 0.0,
        "currently_stored_power": 0.0,
        "total_power_storage": 0.0,
    },
    "/api/v1/factions": [],
    "/api/v1/ui/alerts?map_id=0": [],
}

_POST_OK = b'{"success": true, "errors": [], "warnings": []}'

_STATEFUL_COLONIST_IDS = ("101", "102", "103")


def _rect_from_points(
    pa: dict[str, Any] | None, pb: dict[str, Any] | None,
) -> tuple[int, int, int, int]:
    ax = int((pa or {}).get("x", 0))
    az = int((pa or {}).get("z", 0))
    bx = int((pb or {}).get("x", ax))
    bz = int((pb or {}).get("z", az))
    return (min(ax, bx), min(az, bz), max(ax, bx), max(az, bz))


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax1, az1, ax2, az2 = a
    bx1, bz1, bx2, bz2 = b
    return not (ax2 < bx1 or ax1 > bx2 or az2 < bz1 or az1 > bz2)


def _rect_area(r: tuple[int, int, int, int]) -> int:
    return (r[2] - r[0] + 1) * (r[3] - r[1] + 1)


def _json_response(payload: Any, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        content=json.dumps(payload).encode(),
        headers={"content-type": "application/json"},
    )


class MockRimAPI:
    """In-memory RIMAPI mock with optional deterministic stateful simulation.

    Records every POST in ``self.posts``. When ``stateful=False`` (default),
    state is static and matches historical smoke behavior byte-for-byte.
    When ``stateful=True``, writes mutate an in-memory colony simulation and
    each unpause advances tick/day/farms/research/needs deterministically.
    """

    def __init__(
        self,
        routes: dict[str, dict[str, Any] | list[Any]] | None = None,
        *,
        stateful: bool = False,
        seed: int = 42,
        ticks_per_step: int = 2500,
    ) -> None:
        self.stateful = stateful
        self.seed = seed
        self.ticks_per_step = ticks_per_step
        base = copy.deepcopy(MOCK_ROUTES if routes is None else routes)
        if stateful and routes is None:
            colonists = base.get("/api/v1/colonists")
            if isinstance(colonists, list):
                for idx, col in enumerate(colonists):
                    if isinstance(col, dict) and idx < len(_STATEFUL_COLONIST_IDS):
                        col["colonist_id"] = _STATEFUL_COLONIST_IDS[idx]
        self.routes: dict[str, dict[str, Any] | list[Any]] = base
        self.posts: list[tuple[str, Any]] = []

        self._rng = random.Random(seed)
        self._sim_step = 0
        self._work_priorities: dict[str, dict[str, int]] = {}
        self._growing_rects: list[tuple[int, int, int, int]] = []
        self._stockpile_rects: list[tuple[int, int, int, int]] = []
        self._orders: list[dict[str, Any]] = []
        self._building_power: dict[int, bool] = {}
        self._time_assignments: dict[str, dict[int, str]] = {}
        self._next_building_id = 100
        self._next_zone_id = 1
        self._next_incident_id = 1
        self._active_threats: list[dict[str, Any]] = []
        self.state_hash_history: list[str] = []
        if self.stateful:
            self.state_hash_history.append(self.state_hash())

    def _find_colonist(self, pawn_id: Any) -> dict[str, Any] | None:
        colonists = self.routes.get("/api/v1/colonists")
        if not isinstance(colonists, list) or not colonists:
            return None
        target = str(pawn_id)
        for col in colonists:
            if isinstance(col, dict) and str(col.get("colonist_id")) == target:
                return col
        # Fallback for custom routes using non-numeric IDs (client._int_id -> 0).
        if target in ("0", ""):
            first = colonists[0]
            return first if isinstance(first, dict) else None
        return None

    def _stored_delta(self, def_name: str, delta: int) -> None:
        stored = self.routes.get("/api/v1/resources/stored?map_id=0")
        if not isinstance(stored, dict):
            return
        items = stored.get("Resources")
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, dict) and item.get("def_name") == def_name:
                item["stack_count"] = max(0, int(item.get("stack_count", 0)) + delta)
                return
        if delta > 0:
            items.append({"def_name": def_name, "stack_count": delta})

    def _has_research_bench(self) -> bool:
        buildings = self.routes.get("/api/v1/map/buildings?map_id=0")
        if not isinstance(buildings, list):
            return False
        for b in buildings:
            if isinstance(b, dict):
                name = str(b.get("def_name", b.get("def", ""))).lower().replace("_", "")
                if "researchbench" in name:
                    return True
        return False

    def _refresh_alerts(self) -> None:
        gs = self.routes.get("/api/v1/game/state")
        alerts: list[dict[str, Any]] = []
        if isinstance(gs, dict) and float(gs.get("food_days", 0.0)) < 3.0:
            alerts.append({
                "label": "Low food",
                "explanation": "Colony food reserves are below 3 days.",
                "priority": "High",
                "targets": [],
                "cells": [],
            })
        if self._active_threats:
            alerts.append({
                "label": "Raid",
                "explanation": f"{len(self._active_threats)} active threat(s).",
                "priority": "Critical",
                "targets": [],
                "cells": [],
            })
        self.routes["/api/v1/ui/alerts?map_id=0"] = alerts

    def state_hash(self) -> str:
        """Canonical SHA-256 hex digest of the deterministic simulation state."""
        payload = {
            "routes": self.routes,
            "work_priorities": self._work_priorities,
            "growing_rects": [list(r) for r in self._growing_rects],
            "stockpile_rects": [list(r) for r in self._stockpile_rects],
            "orders": self._orders,
            "building_power": {str(k): v for k, v in sorted(self._building_power.items())},
            "time_assignments": {
                k: {str(h): a for h, a in sorted(v.items())}
                for k, v in sorted(self._time_assignments.items())
            },
            "active_threats": self._active_threats,
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def advance_tick(self) -> str:
        """Advance the simulated colony by ``ticks_per_step`` deterministically."""
        self._sim_step += 1
        gs = self.routes.get("/api/v1/game/state")
        colonists = self.routes.get("/api/v1/colonists")
        farm = self.routes.get("/api/v1/map/farm/summary?map_id=0")
        res = self.routes.get("/api/v1/resources/summary?map_id=0")
        research = self.routes.get("/api/v1/research/summary")

        if isinstance(gs, dict):
            new_tick = int(gs.get("tick", 0)) + self.ticks_per_step
            gs["tick"] = new_tick
            gs["day"] = new_tick // 60000

        # Farms grow and produce food.
        harvest_bonus = 0.0
        if isinstance(farm, dict) and int(farm.get("total_growing_zones", 0)) > 0:
            planted = int(farm.get("planted_cells", 0))
            zones = int(farm.get("total_growing_zones", 0))
            farm["planted_cells"] = min(zones * 36, planted + zones * 4)
            if self._sim_step % 3 == 0:
                farm["harvestable_cells"] = min(
                    int(farm["planted_cells"]),
                    int(farm.get("harvestable_cells", 0)) + zones * 2,
                )
                harvest_bonus = float(zones * 6)

        # Update food and food_days.
        if isinstance(res, dict) and isinstance(gs, dict):
            crit = res.setdefault("critical_resources", {})
            fs = crit.setdefault("food_summary", {})
            pop = max(int(gs.get("population", 1)), 1)
            consumption = float(pop) * 0.8
            new_food = max(0.0, float(fs.get("food_total", 0.0)) - consumption + harvest_bonus)
            fs["food_total"] = round(new_food, 2)
            gs["food_days"] = round(new_food / (pop * 4.0), 2)

        # Research advances when a project is active (faster with bench + assigned pawn).
        if isinstance(research, dict) and research.get("current_project"):
            has_bench = self._has_research_bench()
            researcher_assigned = any(
                pri.get("Research", 4) <= 2 for pri in self._work_priorities.values()
            )
            delta = 0.01
            if has_bench:
                delta += 0.04
            if researcher_assigned:
                delta += 0.04
            prog = round(float(research.get("progress", 0.0)) + delta, 4)
            if prog >= 1.0:
                finished = str(research["current_project"])
                completed = list(research.get("completed", []))
                if finished not in completed:
                    completed.append(finished)
                available = [p for p in research.get("available", []) if p != finished]
                research["completed"] = completed
                research["available"] = available
                research["current_project"] = available[0] if available else None
                research["progress"] = 0.0
            else:
                research["progress"] = prog

        # Colonist needs, mood, and threat interactions.
        any_drafted = False
        if isinstance(colonists, list):
            moods: list[float] = []
            for col in colonists:
                if not isinstance(col, dict):
                    continue
                if col.get("is_drafted"):
                    any_drafted = True
                needs = col.setdefault("needs", {})
                food_n = float(needs.get("food", 0.5))
                rest_n = float(needs.get("rest", 0.6))
                jitter = self._rng.uniform(-0.02, 0.02)
                needs["food"] = round(max(0.0, min(1.0, food_n - 0.01 + jitter)), 4)
                needs["rest"] = round(max(0.0, min(1.0, rest_n - 0.008 + jitter)), 4)
                mood_drift = self._rng.uniform(-0.015, 0.02)
                col["mood"] = round(
                    max(0.0, min(1.0, float(col.get("mood", 0.5)) + mood_drift)), 4,
                )
                moods.append(float(col["mood"]))
            if moods and isinstance(gs, dict):
                gs["mood_average"] = round(sum(moods) / len(moods), 4)

        if self._active_threats:
            if any_drafted:
                self._active_threats.clear()
                self.routes["/api/v1/incidents?map_id=0"] = {"incidents": []}
            elif isinstance(colonists, list):
                for col in colonists:
                    if isinstance(col, dict):
                        col["health"] = round(max(0.1, float(col.get("health", 1.0)) - 0.03), 4)

        self._refresh_alerts()
        digest = self.state_hash()
        self.state_hash_history.append(digest)
        return digest

    def _apply_stateful_post(self, path: str, query: dict[str, list[str]], body: Any) -> Any:
        payload = body if isinstance(body, dict) else {}

        if path == "/api/v1/game/speed":
            speed_raw = query.get("speed", [payload.get("speed", 0)])[0]
            try:
                speed = int(speed_raw)
            except (TypeError, ValueError):
                speed = 0
            if speed > 0:
                self.advance_tick()
            return {"success": True, "errors": [], "warnings": [], "speed": speed}

        if path == "/api/v1/builder/check-zone":
            rect = _rect_from_points(payload.get("point_a"), payload.get("point_b"))
            total = _rect_area(rect)
            overlapped = any(_rects_overlap(rect, prev) for prev in self._growing_rects)
            return {
                "success": True,
                "data": {
                    "total_cells": total,
                    "free_cells": 0 if overlapped else total,
                    "occupied_cells": total if overlapped else 0,
                    "already_covered": overlapped,
                },
            }

        if path == "/api/v1/map/zone/growing":
            rect = _rect_from_points(payload.get("point_a"), payload.get("point_b"))
            self._growing_rects.append(rect)
            plant_def = str(payload.get("plant_def", "Plant_Potato"))
            zone_id = f"zone_grow_{self._next_zone_id}"
            self._next_zone_id += 1
            cells = _rect_area(rect)
            zones = self.routes.setdefault("/api/v1/map/zones?map_id=0", [])
            if isinstance(zones, list):
                zones.append({
                    "zone_id": zone_id,
                    "zone_type": "growing",
                    "label": f"Growing zone {self._next_zone_id - 1}",
                    "cell_count": cells,
                    "plant_def": plant_def,
                })
            farm = self.routes.get("/api/v1/map/farm/summary?map_id=0")
            if isinstance(farm, dict):
                farm["total_growing_zones"] = int(farm.get("total_growing_zones", 0)) + 1
                crops = farm.setdefault("crops", {})
                if isinstance(crops, dict):
                    crops[plant_def] = int(crops.get(plant_def, 0)) + cells
            return {"success": True, "errors": [], "warnings": [], "zone_id": zone_id}

        if path == "/api/v1/map/zone/stockpile":
            rect = _rect_from_points(payload.get("point_a"), payload.get("point_b"))
            self._stockpile_rects.append(rect)
            zone_id = f"zone_stock_{self._next_zone_id}"
            self._next_zone_id += 1
            cells = _rect_area(rect)
            zones = self.routes.setdefault("/api/v1/map/zones?map_id=0", [])
            if isinstance(zones, list):
                zones.append({
                    "zone_id": zone_id,
                    "zone_type": "stockpile",
                    "label": str(payload.get("name") or f"Stockpile {self._next_zone_id - 1}"),
                    "cell_count": cells,
                })
            gs = self.routes.get("/api/v1/game/state")
            if isinstance(gs, dict):
                gs["wealth"] = round(float(gs.get("wealth", 0.0)) + 25.0, 2)
            return {"success": True, "errors": [], "warnings": [], "zone_id": zone_id}

        if path == "/api/v1/builder/blueprint":
            pos = payload.get("position") or {}
            base_x = int(pos.get("x", 0))
            base_z = int(pos.get("z", 0))
            bp = payload.get("blueprint") or {}
            bp_buildings = bp.get("buildings") if isinstance(bp, dict) else []
            buildings = self.routes.setdefault("/api/v1/map/buildings?map_id=0", [])
            gs = self.routes.get("/api/v1/game/state")
            for b in bp_buildings or []:
                if not isinstance(b, dict):
                    continue
                def_name = str(b.get("def_name", "Wall"))
                stuff = str(b.get("stuff_def_name", "WoodLog"))
                bid = f"s_{self._next_building_id}"
                self._next_building_id += 1
                if isinstance(buildings, list):
                    buildings.append({
                        "id": bid,
                        "def_name": def_name,
                        "position": {
                            "x": base_x + int(b.get("rel_x", 0)),
                            "y": 0,
                            "z": base_z + int(b.get("rel_z", 0)),
                        },
                        "hit_points": 180.0,
                        "max_hit_points": 180.0,
                    })
                self._stored_delta(stuff, -10)
                if isinstance(gs, dict):
                    gs["wealth"] = round(float(gs.get("wealth", 0.0)) + 150.0, 2)
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/colonist/work-priority":
            pid = str(payload.get("id", ""))
            work = str(payload.get("work", ""))
            priority = int(payload.get("priority", 3))
            if work:
                self._work_priorities.setdefault(pid, {})[work] = priority
            col = self._find_colonist(pid)
            if col is not None and work and priority <= 2:
                col["current_job"] = work.lower()
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/research/target":
            name = query.get("name", [payload.get("name", "")])[0]
            research = self.routes.get("/api/v1/research/summary")
            if isinstance(research, dict) and name:
                if research.get("current_project") != name:
                    research["current_project"] = name
                    research["progress"] = 0.0
                    avail = research.setdefault("available", [])
                    if isinstance(avail, list) and name not in avail:
                        avail.append(name)
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/research/stop":
            research = self.routes.get("/api/v1/research/summary")
            if isinstance(research, dict):
                research["current_project"] = None
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/pawn/edit/status":
            col = self._find_colonist(payload.get("pawn_id"))
            if col is not None and "is_drafted" in payload:
                col["is_drafted"] = bool(payload["is_drafted"])
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/pawn/edit/position":
            col = self._find_colonist(payload.get("pawn_id"))
            pos = payload.get("position")
            if col is not None and isinstance(pos, dict):
                col["position"] = [int(pos.get("x", 0)), int(pos.get("z", 0))]
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/pawn/job":
            col = self._find_colonist(payload.get("pawn_id"))
            if col is not None:
                col["current_job"] = str(payload.get("job_def", "")).lower() or None
            self._orders.append({"path": path, "payload": copy.deepcopy(payload)})
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/pawn/medical/tend":
            patient = self._find_colonist(payload.get("patient_pawn_id"))
            if patient is not None:
                patient["health"] = round(min(1.0, float(patient.get("health", 0.5)) + 0.1), 4)
            self._stored_delta("MedicineIndustrial", -1)
            self._orders.append({"path": path, "payload": copy.deepcopy(payload)})
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/pawn/medical/bed-rest":
            patient = self._find_colonist(payload.get("patient_pawn_id"))
            if patient is not None:
                patient["current_job"] = "bed_rest"
            self._orders.append({"path": path, "payload": copy.deepcopy(payload)})
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/colonist/time-assignment":
            pid = str(payload.get("pawn_id", ""))
            hour = int(payload.get("hour", 0))
            assignment = str(payload.get("assignment", "Anything"))
            self._time_assignments.setdefault(pid, {})[hour] = assignment
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/map/building/power":
            bid_raw = query.get("buildingId", [str(payload.get("building_id", 0))])[0]
            on_raw = query.get("powerOn", [str(payload.get("power_on", "true"))])[0]
            try:
                building_id = int(bid_raw)
            except (TypeError, ValueError):
                building_id = 0
            self._building_power[building_id] = str(on_raw).lower() in ("true", "1", "yes")
            return {"success": True, "errors": [], "warnings": []}

        if path in (
            "/api/v1/order/designate/area",
            "/api/v1/map/repair/rect",
            "/api/v1/map/destroy/rect",
        ):
            self._orders.append({"path": path, "payload": copy.deepcopy(payload)})
            return {"success": True, "errors": [], "warnings": []}

        if path == "/api/v1/incident/trigger":
            name = str(payload.get("name", "RaidEnemy"))
            threat = {
                "threat_id": f"inc_{self._next_incident_id}",
                "threat_type": name,
                "faction": "Pirates",
                "enemy_count": int(
                    (payload.get("incident_parms") or {}).get("enemy_count", 2),
                ),
                "threat_level": float(
                    (payload.get("incident_parms") or {}).get("points", 120.0),
                ) / 100.0,
            }
            self._next_incident_id += 1
            self._active_threats.append(threat)
            self.routes["/api/v1/incidents?map_id=0"] = {
                "incidents": copy.deepcopy(self._active_threats),
            }
            self._refresh_alerts()
            return {"success": True, "errors": [], "warnings": [], "incident": threat}

        if path == "/api/v1/map/weather/change":
            weather = self.routes.get("/api/v1/map/weather?map_id=0")
            if isinstance(weather, dict):
                weather["weather"] = str(payload.get("name", "clear"))
            return {"success": True, "errors": [], "warnings": []}

        return {"success": True, "errors": [], "warnings": []}

    def handler(self, request: httpx.Request) -> httpx.Response:
        raw = request.url.raw_path.decode()
        parsed = urlsplit(raw)
        path = parsed.path
        if request.method == "POST":
            body: Any = None
            if request.content:
                try:
                    body = json.loads(request.content)
                except json.JSONDecodeError:
                    body = request.content.decode(errors="replace")
            self.posts.append((path, body))
            if self.stateful:
                result = self._apply_stateful_post(path, parse_qs(parsed.query), body)
                return _json_response(result)
            return httpx.Response(
                200, content=_POST_OK, headers={"content-type": "application/json"},
            )
        for key in (raw, path):
            if key in self.routes:
                return _json_response(self.routes[key])
        return httpx.Response(404, content=b"Not found")

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def attach(self, client: RimAPIClient, base_url: str = "http://mock") -> RimAPIClient:
        """Point an (entered) RimAPIClient at this mock."""
        client._client = httpx.AsyncClient(transport=self.transport(), base_url=base_url)
        return client


def make_mock_transport() -> httpx.MockTransport:
    return MockRimAPI().transport()
