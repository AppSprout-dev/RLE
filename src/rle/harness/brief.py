"""Harness-neutral scenario brief.

Every harness receives the same facts: what the scenario asks for, the
current colony state, the deterministic MAP_SUMMARY (verified build / farm /
stockpile sites, water to avoid), and the action catalog it may use. Anything
beyond that — role splits, bootstrap playbooks, phase-dependent temperature,
tool-call framing — is the harness's own prompt engineering and is part of
what the benchmark measures.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict

from rle.rimapi.api_catalog import visible_write_catalog
from rle.rimapi.schemas import GameState, is_research_bench_def
from rle.rimapi.sse_client import RimAPIEvent
from rle.scenarios.schema import ScenarioConfig

BriefMode = Literal["full", "delta"]

# Colonist fields worth a harness's attention (full dumps blow context budgets).
_COLONIST_FIELDS = (
    "colonist_id", "name", "health", "mood", "current_job", "is_drafted", "position",
)
_MAX_EVENTS = 12

_MISSING_BENCH_CUE = (
    "RESEARCH: no research bench on the map — colonists cannot finish tech "
    "(research score stays at the seed floor). Blueprint SimpleResearchBench "
    "before research_target, or the write fails with bench/prereqs missing."
)


def research_bench_present(state: GameState) -> bool:
    """True when GameState.structures includes a research bench."""
    return any(is_research_bench_def(s.def_name) for s in state.map.structures)


def build_map_summary(state: GameState) -> str | None:
    """Compact (~500 token) spatial summary from terrain + zone + room data.

    Coordinates here are verified against the terrain grid; harnesses are told
    to use them verbatim rather than invent positions.
    """
    terrain = state.map.terrain
    if terrain is None:
        return None

    lines: list[str] = []
    cx, cz = terrain.colony_center
    lines.append(f"Colony center: ({cx}, {cz}).")

    if terrain.recommended_shelter:
        s = terrain.recommended_shelter
        lines.append(
            f"SHELTER SITE (verified solid ground): "
            f"place walls/doors/beds at ({s.x1},{s.z1})-({s.x2},{s.z2}). "
            f"ALL blueprint actions MUST use x,z within this rectangle."
        )
    if terrain.recommended_farm:
        f = terrain.recommended_farm
        lines.append(
            f"FARM SITE (verified fertile soil): "
            f"place growing_zone at x1={f.x1},z1={f.z1},x2={f.x2},z2={f.z2}. "
            f"ALL growing_zone actions MUST use these exact coordinates."
        )
    if terrain.recommended_stockpile:
        sp = terrain.recommended_stockpile
        lines.append(
            f"STOCKPILE SITE (verified solid ground): "
            f"place stockpile_zone at x1={sp.x1},z1={sp.z1},"
            f"x2={sp.x2},z2={sp.z2}."
        )

    if terrain.water_areas:
        water_strs = [f"({w.x1},{w.z1})-({w.x2},{w.z2})" for w in terrain.water_areas]
        lines.append(f"WATER (do NOT build here): {', '.join(water_strs)}.")

    if state.map.zones:
        zone_strs = [
            f"{z.label} ({z.zone_type}, {z.cell_count} cells)"
            for z in state.map.zones[:8]
        ]
        lines.append(f"Zones: {'; '.join(zone_strs)}.")
    else:
        lines.append("Zones: NONE — create stockpile and growing zone NOW.")

    real_rooms = [r for r in state.map.rooms if r.size > 1]
    if real_rooms:
        room_strs = [f"{r.role} ({r.size} cells, {r.bed_count} beds)" for r in real_rooms[:6]]
        lines.append(f"Rooms: {'; '.join(room_strs)}.")
    else:
        lines.append(
            "Rooms: NONE — colonists sleeping outside. "
            "Build shelter IMMEDIATELY."
        )

    if state.map.ore_deposits:
        ore_strs = [
            f"{o.def_name} ({o.count} cells"
            + (f", near ({o.positions[0][0]},{o.positions[0][1]})" if o.positions else "")
            + ")"
            for o in state.map.ore_deposits[:5]
        ]
        lines.append(f"Ore: {'; '.join(ore_strs)}.")

    fs = state.map.farm_summary
    if fs and fs.total_growing_zones > 0:
        lines.append(
            f"Farms: {fs.total_growing_zones} zones, "
            f"{fs.planted_cells} planted, "
            f"{fs.harvestable_cells} harvestable."
        )

    if not research_bench_present(state):
        lines.append(_MISSING_BENCH_CUE)

    return "\n".join(lines)


def action_catalog() -> list[dict[str, Any]]:
    """Every write a harness may issue, with its parameter shape."""
    out: list[dict[str, Any]] = [
        {"action_type": "no_action", "description": "Do nothing this tick.", "params": {}},
    ]
    for name, raw in sorted(visible_write_catalog().items()):
        entry = cast(dict[str, Any], raw)
        out.append({
            "action_type": name,
            "description": entry.get("description", ""),
            "params": entry.get("params", {}),
        })
    return out


def scenario_goals(scenario: ScenarioConfig | None) -> dict[str, Any]:
    if scenario is None:
        return {}
    return {
        "name": scenario.name,
        "description": scenario.description,
        "difficulty": scenario.difficulty,
        "expected_duration_days": scenario.expected_duration_days,
        "victory": [f"{c.metric} {c.operator} {c.value}" for c in scenario.victory_conditions],
        "failure": [f"{c.metric} {c.operator} {c.value}" for c in scenario.failure_conditions],
        "scoring_weights": dict(scenario.scoring_weights),
    }


def state_snapshot(state: GameState) -> dict[str, Any]:
    """The colony as any harness should see it — no role filtering."""
    return {
        "colony": state.colony.model_dump(),
        "colonists": [
            {k: getattr(c, k) for k in _COLONIST_FIELDS} for c in state.colonists
        ],
        "resources": state.resources.model_dump(),
        "research": state.research.model_dump(),
        "research_bench_present": research_bench_present(state),
        "threats": [t.model_dump() for t in state.threats],
        "alerts": [a.model_dump() for a in state.alerts],
        "weather": state.weather.model_dump(),
        "map": {
            "size": state.map.size,
            "biome": state.map.biome,
            "season": state.map.season,
            "temperature": state.map.temperature,
            "structures": len(state.map.structures),
            "zones": len(state.map.zones),
            "rooms": len([r for r in state.map.rooms if r.size > 1]),
        },
    }


def brief_state_hash(snapshot: dict[str, Any]) -> str:
    """Canonical SHA-256 hex digest over a ``state_snapshot`` dictionary."""
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _diff_colonists(
    prev_list: list[dict[str, Any]],
    curr_list: list[dict[str, Any]],
) -> dict[str, Any] | None:
    prev_by_id = {str(c.get("colonist_id", idx)): c for idx, c in enumerate(prev_list)}
    curr_by_id = {str(c.get("colonist_id", idx)): c for idx, c in enumerate(curr_list)}
    prev_order = [str(c.get("colonist_id", idx)) for idx, c in enumerate(prev_list)]
    curr_order = [str(c.get("colonist_id", idx)) for idx, c in enumerate(curr_list)]

    changed: list[dict[str, Any]] = []
    for cid in curr_order:
        curr_c = curr_by_id[cid]
        prev_c = prev_by_id.get(cid)
        if prev_c is None:
            changed.append(copy.deepcopy(curr_c))
        else:
            patch = {
                k: copy.deepcopy(v) for k, v in curr_c.items() if prev_c.get(k) != v
            }
            if patch:
                patch["colonist_id"] = curr_c.get("colonist_id")
                changed.append(patch)

    removed = [cid for cid in prev_order if cid not in curr_by_id]
    order_changed = prev_order != curr_order
    if not changed and not removed and not order_changed:
        return None
    out: dict[str, Any] = {}
    if changed:
        out["changed"] = changed
    if removed:
        out["removed"] = removed
    if order_changed:
        out["order"] = curr_order
    return out


def compute_brief_state_delta(
    prev_state: dict[str, Any],
    curr_state: dict[str, Any],
) -> dict[str, Any]:
    """Compute a compact, lossless diff between consecutive ``state_snapshot`` dicts."""
    delta: dict[str, Any] = {}
    for key, curr_val in curr_state.items():
        if key not in prev_state:
            delta[key] = copy.deepcopy(curr_val)
            continue
        prev_val = prev_state[key]
        if key == "colonists" and isinstance(prev_val, list) and isinstance(curr_val, list):
            col_diff = _diff_colonists(prev_val, curr_val)
            if col_diff is not None:
                delta[key] = col_diff
        elif isinstance(prev_val, dict) and isinstance(curr_val, dict):
            sub = {k: copy.deepcopy(v) for k, v in curr_val.items() if prev_val.get(k) != v}
            removed_keys = [k for k in prev_val if k not in curr_val]
            if removed_keys:
                sub["__removed__"] = removed_keys
            if sub:
                delta[key] = sub
        elif prev_val != curr_val:
            delta[key] = copy.deepcopy(curr_val)
    return delta


def reconstruct_brief_state(
    prev_state: dict[str, Any],
    delta: dict[str, Any],
) -> dict[str, Any]:
    """Losslessly reconstruct ``curr_state`` from ``prev_state`` and ``delta``."""
    out = copy.deepcopy(prev_state)
    for key, patch in delta.items():
        if key == "colonists" and isinstance(patch, dict) and isinstance(out.get(key), list):
            existing = {
                str(c.get("colonist_id", idx)): copy.deepcopy(c)
                for idx, c in enumerate(out[key])
            }
            order = [str(c.get("colonist_id", idx)) for idx, c in enumerate(out[key])]
            for rem in patch.get("removed", []):
                existing.pop(str(rem), None)
                if str(rem) in order:
                    order.remove(str(rem))
            for entry in patch.get("changed", []):
                cid = str(entry.get("colonist_id"))
                if cid in existing:
                    existing[cid].update(copy.deepcopy(entry))
                else:
                    existing[cid] = copy.deepcopy(entry)
                    order.append(cid)
            final_order = patch.get("order", order)
            out[key] = [existing[str(cid)] for cid in final_order if str(cid) in existing]
        elif isinstance(patch, dict) and isinstance(out.get(key), dict):
            merged = copy.deepcopy(out[key])
            for rem in patch.get("__removed__", []):
                merged.pop(rem, None)
            for k, v in patch.items():
                if k == "__removed__":
                    continue
                merged[k] = copy.deepcopy(v)
            out[key] = merged
        else:
            out[key] = copy.deepcopy(patch)
    return out


class ScenarioBrief(BaseModel):
    """What the environment tells a harness at the start of a tick."""

    model_config = ConfigDict(frozen=True)

    tick: int
    day: int
    macro_time: float
    goals: dict[str, Any]
    state: dict[str, Any]
    map_summary: str | None
    recent_events: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    brief_mode: BriefMode = "full"
    is_keyframe: bool = True
    base_tick: int | None = None
    state_hash: str = ""
    state_delta: dict[str, Any] | None = None
    map_summary_changed: bool = True

    def to_text(self, *, full: bool = False) -> str:
        """Plain-text rendering for prompt-based harnesses.

        When ``brief_mode="delta"`` and this tick is not a keyframe, emits a
        compact structured diff unless ``full=True`` is requested.
        """
        if not full and self.brief_mode == "delta" and not self.is_keyframe:
            parts = [
                f"# RimWorld colony — tick {self.tick}, day {self.day} "
                f"(run progress {self.macro_time:.0%}, delta from tick {self.base_tick}, "
                f"state_hash={self.state_hash[:12]})",
            ]
            if self.map_summary_changed and self.map_summary:
                parts.append(f"## MAP_SUMMARY (changed)\n{self.map_summary}")
            delta_payload = self.state_delta or {}
            if delta_payload:
                parts.append("## State delta\n" + _render(delta_payload))
            else:
                parts.append("## State delta\n(no state changes)")
            if self.recent_events:
                parts.append(
                    "## Recent events\n"
                    + "\n".join(f"- {e['event_type']}: {e['data']}" for e in self.recent_events),
                )
            parts.append(
                "Call get_brief(full=true) for full state, MAP_SUMMARY, and action catalog.",
            )
            return "\n\n".join(parts)

        parts = [
            f"# RimWorld colony — tick {self.tick}, day {self.day} "
            f"(run progress {self.macro_time:.0%})",
        ]
        if self.goals:
            g = self.goals
            parts.append(
                f"## Scenario: {g.get('name')} ({g.get('difficulty')})\n{g.get('description')}\n"
                f"Victory: {'; '.join(g.get('victory', []))}\n"
                f"Failure: {'; '.join(g.get('failure', []))}",
            )
        if self.map_summary:
            parts.append(f"## MAP_SUMMARY\n{self.map_summary}")
        parts.append("## State\n" + _render(self.state))
        if self.recent_events:
            parts.append(
                "## Recent events\n"
                + "\n".join(f"- {e['event_type']}: {e['data']}" for e in self.recent_events),
            )
        parts.append(
            "## Actions available\n"
            + "\n".join(
                f"- {a['action_type']}: {a['description']} params={a['params']}"
                for a in self.actions
            ),
        )
        return "\n\n".join(parts)


def _render(data: dict[str, Any], indent: int = 0) -> str:
    lines: list[str] = []
    pad = "  " * indent
    for key, value in data.items():
        if isinstance(value, dict):
            lines.append(f"{pad}{key}:")
            lines.append(_render(value, indent + 1))
        elif isinstance(value, list):
            lines.append(f"{pad}{key}: {value}")
        else:
            lines.append(f"{pad}{key}: {value}")
    return "\n".join(lines)


def build_brief(
    state: GameState,
    *,
    tick: int,
    macro_time: float,
    scenario: ScenarioConfig | None = None,
    events: list[RimAPIEvent] | None = None,
    brief_mode: BriefMode = "full",
    prev_brief: ScenarioBrief | None = None,
    keyframe_interval: int = 10,
) -> ScenarioBrief:
    curr_snapshot = state_snapshot(state)
    curr_hash = brief_state_hash(curr_snapshot)
    curr_map_summary = build_map_summary(state)

    is_keyframe = (
        brief_mode == "full"
        or prev_brief is None
        or tick == 0
        or (keyframe_interval > 0 and tick % keyframe_interval == 0)
    )
    state_delta: dict[str, Any] | None = None
    base_tick: int | None = None
    map_changed = True
    if not is_keyframe:
        assert prev_brief is not None
        base_tick = prev_brief.tick
        state_delta = compute_brief_state_delta(prev_brief.state, curr_snapshot)
        map_changed = curr_map_summary != prev_brief.map_summary

    return ScenarioBrief(
        tick=tick,
        day=state.colony.day,
        macro_time=macro_time,
        goals=scenario_goals(scenario),
        state=curr_snapshot,
        map_summary=curr_map_summary,
        recent_events=[
            {"event_type": e.event_type, "data": str(e.data)[:200]}
            for e in (events or [])[:_MAX_EVENTS]
        ],
        actions=action_catalog(),
        brief_mode=brief_mode,
        is_keyframe=is_keyframe,
        base_tick=base_tick,
        state_hash=curr_hash,
        state_delta=state_delta,
        map_summary_changed=map_changed,
    )
