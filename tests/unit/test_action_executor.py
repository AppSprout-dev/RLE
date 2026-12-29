"""Tests for ActionExecutor."""

from __future__ import annotations

from unittest.mock import AsyncMock

from rle.agents.actions import Action, ActionPlan
from rle.orchestration.action_executor import ActionExecutor


def _make_plan(*actions: Action) -> ActionPlan:
    return ActionPlan(role="test", tick=1, actions=list(actions))


class TestExecute:
    async def test_no_action_excluded_from_totals(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(action_type="no_action"))
        result = await executor.execute(plan)
        assert result.executed == 0
        assert result.failed == 0
        assert result.total == 0

    async def test_not_implemented_counted_as_failed(self) -> None:
        client = AsyncMock()
        client.set_research_target = AsyncMock(side_effect=NotImplementedError)
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="set_research_target",
                parameters={"project": "electricity"},
            )
        )
        result = await executor.execute(plan)
        assert result.executed == 0
        assert result.failed == 1
        assert result.total == 1

    async def test_execution_result_counts_exclude_no_action(self) -> None:
        """NO_ACTION is excluded from totals; only real actions count."""
        client = AsyncMock()
        client.set_research_target = AsyncMock(side_effect=NotImplementedError)
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(action_type="no_action"),
            Action(
                action_type="set_research_target",
                parameters={"project": "electricity"},
            ),
            Action(action_type="no_action"),
        )
        result = await executor.execute(plan)
        assert result.executed == 0
        assert result.failed == 1
        assert result.total == 1

    async def test_empty_plan(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan()
        result = await executor.execute(plan)
        assert result.executed == 0
        assert result.failed == 0
        assert result.total == 0

    async def test_pending_upstream_action_succeeds(self) -> None:
        """Valid haul_resource alias resolves to work_priority and executes."""
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="haul_resource",
                target_colonist_id="1",
                parameters={"Hauling": 1},
            )
        )
        result = await executor.execute(plan)
        assert result.executed == 1
        assert result.failed == 0

    async def test_missing_colonist_id_fails_visibly(self) -> None:
        """Pawn-targeting actions without a colonist ID fail for parity with MCP."""
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(action_type="draft", parameters={"is_drafted": True}))
        result = await executor.execute(plan)
        assert result.executed == 0
        assert result.failed == 1
        assert result.outcomes[0].success is False
        assert "target_colonist_id is required" in (result.outcomes[0].error or "")
        client.draft_colonist.assert_not_awaited()

    async def test_toggle_power_missing_building_id_fails_visibly(self) -> None:
        """toggle_power without building_id fails instead of silently succeeding."""
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(action_type="toggle_power", parameters={"power_on": False}))
        result = await executor.execute(plan)
        assert result.executed == 0
        assert result.failed == 1
        assert result.outcomes[0].success is False
        assert "building_id" in (result.outcomes[0].error or "")
        client.toggle_power.assert_not_awaited()

    async def test_unknown_endpoint_fails_visibly(self) -> None:
        """Unknown endpoints fail instead of silently counting as executed."""
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(action_type="nonexistent_write_action", parameters={}))
        result = await executor.execute(plan)
        assert result.executed == 0
        assert result.failed == 1
        assert result.outcomes[0].success is False
        assert "Unknown action endpoint" in (result.outcomes[0].error or "")


class TestOutcomes:
    """ExecutionResult.outcomes carries per-action success/error so the
    game loop can surface failures back to agents next tick."""

    async def test_success_outcome_recorded(self) -> None:
        from rle.orchestration.action_executor import ActionExecutor
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(action_type="set_work_priority",
                   target_colonist_id="42", parameters={"Growing": 1}),
        )
        result = await executor.execute(plan)
        assert len(result.outcomes) == 1
        outcome = result.outcomes[0]
        assert outcome.success is True
        assert outcome.action_type == "set_work_priority"
        assert outcome.target_colonist_id == "42"
        assert outcome.error is None

    async def test_rimapi_error_extracted_into_outcome(self) -> None:
        """RIMAPI's JSON error envelope is unwrapped to a clean human-readable string."""
        from rle.orchestration.action_executor import ActionExecutor
        from rle.rimapi.client import RimAPIResponseError
        client = AsyncMock()
        client.set_research_target = AsyncMock(side_effect=RimAPIResponseError(
            500,
            '{"success":false,"errors":["Research project \'Electricity\' is already finished."],'
            '"warnings":[],"timestamp":"2026-05-16T06:00:00Z"}',
        ))
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(action_type="set_research_target", parameters={"project": "Electricity"}),
        )
        result = await executor.execute(plan)
        assert result.failed == 1
        assert len(result.outcomes) == 1
        outcome = result.outcomes[0]
        assert outcome.success is False
        assert outcome.error == "Research project 'Electricity' is already finished."

    async def test_generic_exception_message_captured(self) -> None:
        from rle.orchestration.action_executor import ActionExecutor
        client = AsyncMock()
        client.set_research_target = AsyncMock(side_effect=RuntimeError("boom"))
        executor = ActionExecutor(client)
        plan = _make_plan(Action(action_type="set_research_target", parameters={}))
        result = await executor.execute(plan)
        assert result.outcomes[0].success is False
        assert result.outcomes[0].error == "boom"

    async def test_outcomes_preserve_order(self) -> None:
        """no_action is skipped; outcomes only cover dispatched actions in order."""
        from rle.orchestration.action_executor import ActionExecutor
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(action_type="no_action"),
            Action(action_type="draft_colonist", target_colonist_id="1"),
            Action(action_type="draft_colonist", target_colonist_id="2"),
        )
        result = await executor.execute(plan)
        assert [o.target_colonist_id for o in result.outcomes] == ["1", "2"]


class TestGrowingZoneIdempotency:
    """Overlapping growing-zone repeats are success-by-state: the farm
    already exists, so we must not recreate or score the repeat as failure."""

    def _zone(self, x1: int, z1: int, x2: int, z2: int) -> Action:
        return Action(
            action_type="growing_zone",
            parameters={
                "map_id": 0, "plant_def": "Plant_Rice",
                "x1": x1, "z1": z1, "x2": x2, "z2": z2,
            },
        )

    async def test_first_growing_zone_succeeds(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        result = await executor.execute(_make_plan(self._zone(132, 137, 139, 144)))
        assert result.executed == 1
        client.create_growing_zone.assert_awaited_once()

    async def test_overlapping_repeat_is_already_satisfied(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        await executor.execute(_make_plan(self._zone(132, 137, 139, 144)))
        result = await executor.execute(_make_plan(self._zone(132, 137, 139, 144)))
        assert result.executed == 1
        assert result.failed == 0
        client.create_growing_zone.assert_awaited_once()

    async def test_non_overlapping_zone_allowed(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        await executor.execute(_make_plan(self._zone(132, 137, 139, 144)))
        result = await executor.execute(_make_plan(self._zone(150, 150, 157, 157)))
        assert result.executed == 1
        assert client.create_growing_zone.await_count == 2


class TestStockpileZoneIdempotency:
    """Stockpile overlaps log one RimWorld error PER CELL ('overwriting slot
    group square'), spamming the dev log. Same guard as growing zones."""

    def _zone(self, x1: int, z1: int, x2: int, z2: int) -> Action:
        return Action(
            action_type="stockpile_zone",
            parameters={"map_id": 0, "x1": x1, "z1": z1, "x2": x2, "z2": z2},
        )

    async def test_first_stockpile_succeeds(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        result = await executor.execute(_make_plan(self._zone(132, 134, 136, 140)))
        assert result.executed == 1
        client.create_stockpile_zone.assert_awaited_once()

    async def test_overlapping_repeat_is_rejected(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        await executor.execute(_make_plan(self._zone(132, 134, 136, 140)))
        result = await executor.execute(_make_plan(self._zone(132, 134, 136, 140)))
        assert result.failed == 1
        assert result.executed == 0
        assert result.outcomes[0].error is not None
        assert "already" in result.outcomes[0].error.lower()
        client.create_stockpile_zone.assert_awaited_once()

    async def test_non_overlapping_stockpile_allowed(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        await executor.execute(_make_plan(self._zone(132, 134, 136, 140)))
        result = await executor.execute(_make_plan(self._zone(150, 150, 154, 154)))
        assert result.executed == 1
        assert client.create_stockpile_zone.await_count == 2

    async def test_growing_and_stockpile_guards_are_independent(self) -> None:
        """A stockpile may legitimately sit where no growing zone is — the two
        guards must not share state."""
        client = AsyncMock()
        executor = ActionExecutor(client)
        grow = Action(
            action_type="growing_zone",
            parameters={"x1": 10, "z1": 10, "x2": 15, "z2": 15},
        )
        await executor.execute(_make_plan(grow))
        result = await executor.execute(_make_plan(self._zone(10, 10, 15, 15)))
        assert result.executed == 1


class TestStockpilePriorityParsing:
    """Models emit RimWorld's semantic priority words ('important'); the
    handler crashed in int() during the 2026-06-11 spread."""

    def _zone_with_priority(self, priority: object) -> Action:
        return Action(
            action_type="stockpile_zone",
            parameters={"x1": 1, "z1": 1, "x2": 4, "z2": 4, "priority": priority},
        )

    async def test_semantic_priority_word_mapped(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        result = await executor.execute(_make_plan(self._zone_with_priority("important")))
        assert result.executed == 1
        assert client.create_stockpile_zone.await_args.kwargs["priority"] == 4

    async def test_priority_word_case_insensitive(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        await executor.execute(_make_plan(self._zone_with_priority(" Critical ")))
        assert client.create_stockpile_zone.await_args.kwargs["priority"] == 5

    async def test_numeric_priority_passthrough(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        await executor.execute(_make_plan(self._zone_with_priority(2)))
        assert client.create_stockpile_zone.await_args.kwargs["priority"] == 2

    async def test_numeric_string_priority(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        await executor.execute(_make_plan(self._zone_with_priority("4")))
        assert client.create_stockpile_zone.await_args.kwargs["priority"] == 4

    async def test_garbage_priority_falls_back_to_default(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        await executor.execute(_make_plan(self._zone_with_priority("highest")))
        assert client.create_stockpile_zone.await_args.kwargs["priority"] == 3


class TestDispatch:
    async def test_set_work_priority(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="set_work_priority",
                target_colonist_id="12345",
                parameters={"Growing": 1},
            )
        )
        await executor.execute(plan)
        client.set_work_priorities.assert_awaited_once_with("12345", {"Growing": 1})

    async def test_draft_colonist(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(action_type="draft_colonist", target_colonist_id="12345")
        )
        await executor.execute(plan)
        client.draft_colonist.assert_awaited_once_with("12345", True)

    async def test_undraft_colonist(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="undraft_colonist",
                target_colonist_id="12345",
                parameters={"is_drafted": False},
            )
        )
        await executor.execute(plan)
        client.draft_colonist.assert_awaited_once_with("12345", False)

    async def test_place_blueprint(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="place_blueprint",
                parameters={"def_name": "Wall", "x": 10, "z": 20, "map_id": 0},
            )
        )
        await executor.execute(plan)
        client.place_building.assert_awaited_once_with(
            def_name="Wall", x=10, z=20, stuff_def="WoodLog",
            rotation=0, map_id=0,
        )

    async def test_place_blueprint_missing_position_skipped(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="place_blueprint",
                parameters={"def_name": "Wall"},
            )
        )
        await executor.execute(plan)
        client.place_building.assert_not_awaited()

    async def test_move_colonist(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="move_colonist",
                target_colonist_id="12345",
                parameters={"x": 10, "z": 20},
            )
        )
        await executor.execute(plan)
        client.move_colonist.assert_awaited_once_with("12345", 10, 20)

    async def test_assign_researcher(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="assign_researcher",
                target_colonist_id="12345",
                parameters={"Research": 1},
            )
        )
        await executor.execute(plan)
        client.set_work_priorities.assert_awaited_once_with("12345", {"Research": 1})

    async def test_set_recreation_policy(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="set_recreation_policy",
                target_colonist_id="12345",
                parameters={"hours": [18, 19, 20], "assignment": "Joy"},
            )
        )
        await executor.execute(plan)
        assert client.set_time_assignment.await_count == 3
        client.set_time_assignment.assert_any_await("12345", 18, "Joy")
        client.set_time_assignment.assert_any_await("12345", 19, "Joy")
        client.set_time_assignment.assert_any_await("12345", 20, "Joy")

    async def test_set_research_target(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="set_research_target",
                parameters={"project": "electricity"},
            )
        )
        await executor.execute(plan)
        client.set_research_target.assert_awaited_once_with("electricity", force=False)

    async def test_equip_item(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="equip",
                target_colonist_id="12345",
                parameters={"thing_id": 999},
            )
        )
        await executor.execute(plan)
        client.equip_item.assert_awaited_once_with("12345", 999)

    async def test_equip_missing_thing_id_skipped(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(action_type="equip", target_colonist_id="12345")
        )
        result = await executor.execute(plan)
        client.equip_item.assert_not_awaited()
        assert result.executed == 1  # handler ran without error (skipped)

    async def test_repair_rect(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="repair_rect",
                parameters={"map_id": 0, "x1": 10, "z1": 10, "x2": 20, "z2": 20},
            )
        )
        await executor.execute(plan)
        client.repair_rect.assert_awaited_once_with(
            map_id=0, x1=10, z1=10, x2=20, z2=20,
        )

    async def test_destroy_rect(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(
            Action(
                action_type="destroy_rect",
                parameters={"map_id": 0, "x1": 5, "z1": 5, "x2": 15, "z2": 15},
            )
        )
        await executor.execute(plan)
        client.destroy_rect.assert_awaited_once_with(
            map_id=0, x1=5, z1=5, x2=15, z2=15,
        )


class TestWorkPriorityNormalization:
    """Issue #27: accept the parameter shapes models actually emit."""

    async def test_work_type_shape_normalized(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(
            action_type="work_priority",
            target_colonist_id="181",
            parameters={"work_type": "Research", "priority": 2},
        ))
        result = await executor.execute(plan)
        assert result.executed == 1
        client.set_work_priorities.assert_awaited_once_with("181", {"Research": 2})

    async def test_nested_work_priorities_shape_normalized(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(
            action_type="work_priority",
            target_colonist_id="184",
            parameters={"work_priorities": {"Growing": 1, "Hauling": 2}},
        ))
        result = await executor.execute(plan)
        assert result.executed == 1
        client.set_work_priorities.assert_awaited_once_with(
            "184", {"Growing": 1, "Hauling": 2},
        )

    async def test_flat_documented_shape_passes_through(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(
            action_type="work_priority",
            target_colonist_id="187",
            parameters={"Cooking": 1, "Hauling": 1},
        ))
        result = await executor.execute(plan)
        assert result.executed == 1
        client.set_work_priorities.assert_awaited_once_with(
            "187", {"Cooking": 1, "Hauling": 1},
        )

    async def test_garbage_params_fail_visibly(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(
            action_type="work_priority",
            target_colonist_id="181",
            parameters={"note": "make Bob research"},
        ))
        result = await executor.execute(plan)
        assert result.failed == 1
        assert result.outcomes[0].success is False
        assert "WorkType" in (result.outcomes[0].error or "")
        client.set_work_priorities.assert_not_awaited()


class TestJobAssignNormalization:
    """Issue #27: 'job' alias accepted, empty JobDef fails visibly."""

    async def test_job_alias_accepted_with_xz_position(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(
            action_type="job_assign",
            target_colonist_id="184",
            parameters={"job": "Sow", "x": 136, "z": 142},
        ))
        result = await executor.execute(plan)
        assert result.executed == 1
        client.set_colonist_job.assert_awaited_once_with(
            "184", job="Sow", target_thing_id=None, target_position=(136, 142),
        )

    async def test_empty_job_fails_visibly(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(
            action_type="job_assign",
            target_colonist_id="184",
            parameters={"x": 136, "z": 142},
        ))
        result = await executor.execute(plan)
        assert result.failed == 1
        assert "job_def" in (result.outcomes[0].error or "")
        client.set_colonist_job.assert_not_awaited()

    async def test_outcomes_carry_parameters(self) -> None:
        client = AsyncMock()
        executor = ActionExecutor(client)
        plan = _make_plan(Action(
            action_type="job_assign",
            target_colonist_id="184",
            parameters={"job_def": "Mine", "x": 204, "z": 6},
        ))
        result = await executor.execute(plan)
        assert result.outcomes[0].parameters == {"job_def": "Mine", "x": 204, "z": 6}
