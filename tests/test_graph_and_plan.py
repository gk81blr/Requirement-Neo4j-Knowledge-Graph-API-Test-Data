"""Offline tests for graph retrieval, plan guardrails and the generator."""
import json

from kg import config, graph_store, ontology
from kg.generator import generate
from kg.planner import Boundary, DataPlan, drop_invalid, normalise, plan_offline, validate_against_graph

FDD = (config.ROOT / "fdd" / "obbba_fdd.md").read_text(encoding="utf-8")


def ctx():
    return graph_store.retrieve(FDD, graph_store.LocalGraph(ontology.load()))


def test_graph_retrieval_walks_dependencies():
    c = ctx()
    assert {"EarningEntry", "Job", "TaxData"} <= set(c.seeds)
    assert {"Employee", "PayGroup", "PayCalendar", "JobCode", "SOC", "EarningCode"} <= set(c.classes)
    order = c.load_order
    assert order.index("SOC") < order.index("JobCode") < order.index("Job") < order.index("EarningEntry")
    assert order.index("PayCalendar") < order.index("EarningEntry")


def test_offline_plan_is_valid():
    plan, _ = plan_offline(ctx())
    assert plan.employee_count == 20


def test_guardrail_rejects_invented_names():
    c = ctx()
    plan = DataPlan.model_validate(json.loads((config.FIXTURES / "obbba_plan.offline.json").read_text()))
    plan.dimensions[0].values.append("PART_TIME")
    plan.boundaries[0].measure = "annual_bonus"
    plan.special_cases[0].kind = "made_up_case"
    errors = validate_against_graph(plan, c)
    assert len(errors) == 3
    fixed, dropped = drop_invalid(plan, c)
    assert not validate_against_graph(fixed, c) and len(dropped) == 3


def test_generator_is_deterministic_and_complete():
    c = ctx()
    plan, _ = plan_offline(c)
    a, b = generate(plan, c.load_order), generate(plan, c.load_order)
    assert a == b
    assert len(a["rows"]["Employee"]) == 20
    assert not a["warnings"]
    placed = {(t["measure"], t["value"]) for t in a["targets"] if t["type"] == "boundary"}
    assert placed == {(bd.measure, v) for bd in plan.boundaries for v in bd.values}


def _offline():
    return DataPlan.model_validate(json.loads((config.FIXTURES / "obbba_plan.offline.json").read_text()))


def test_offline_plan_passes_boundary_guardrails():
    assert validate_against_graph(_offline(), ctx(), FDD) == []


def test_boundary_values_derived_from_limit():
    """The LLM only names the limit; code makes just-under / at / just-over."""
    plan, _ = plan_offline(ctx(), FDD)
    got = {(b.measure, b.filing_status): b.values for b in plan.boundaries}
    assert got[("annual_tips", None)] == [24999.99, 25000.0, 25000.01]
    assert got[("annual_ot_premium", "SINGLE")] == [12499.99, 12500.0, 12500.01]
    assert got[("projected_magi", "MFJ")] == [299999.0, 300000.0, 300001.0]


def test_guardrail_needs_filing_status_when_measure_has_two_limits():
    plan = _offline()
    for b in plan.boundaries:
        if b.measure == "projected_magi":
            b.filing_status = None
    errors = validate_against_graph(plan, ctx(), FDD)
    assert any("each needs a different filing_status" in e for e in errors)


def test_guardrail_rejects_limit_not_in_fdd():
    plan = _offline()
    plan.boundaries.append(Boundary(measure="annual_tips", filing_status="MFJ", limit=50000))
    errors = validate_against_graph(plan, ctx(), FDD)
    assert any("limit 50000.0 is not stated in the FDD" in e for e in errors)
    fixed, _ = drop_invalid(plan, ctx(), FDD)
    assert all(b.limit != 50000 for b in fixed.boundaries)


def test_normalise_merges_values_listed_as_limits():
    """Live gpt-4o-mini output: test values 24999.99 / 25000.01 returned as separate limits."""
    plan = _offline()
    plan.boundaries += [Boundary(measure="annual_tips", limit=24999.99, source=["TD-02"]),
                        Boundary(measure="annual_tips", limit=25000.01, source=["TD-02"]),
                        Boundary(measure="projected_magi", limit=150001, filing_status="SINGLE", source=["TD-04"])]
    notes = normalise(plan)
    assert len(notes) == 3
    assert validate_against_graph(plan, ctx(), FDD) == []


def test_normalise_sets_standard_filing_status():
    """Live gpt-4o-mini output: 12,500 OT cap without filing status next to the 25,000 MFJ cap."""
    plan = _offline()
    for b in plan.boundaries:
        if b.measure == "annual_ot_premium" and b.limit == 12500:
            b.filing_status = None
    normalise(plan)
    ot = {b.limit: b.filing_status for b in plan.boundaries if b.measure == "annual_ot_premium"}
    assert ot == {12500: "SINGLE", 25000: "MFJ"}
