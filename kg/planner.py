"""LLM planner: FDD + graph context + KB context -> validated data plan.

The LLM decides WHAT data is needed (dimensions, boundary values, special cases).
Code decides HOW to build it (generator.py). Guardrails:
  * JSON mode + Pydantic schema
  * every dimension / value / measure / case kind must exist in the ontology graph
  * one repair retry with the error list, then invalid items are dropped and reported
"""
from __future__ import annotations

import json
import re
from typing import Optional

from pydantic import BaseModel, Field, ValidationError

from kg import config, ontology
from kg.graph_store import GraphContext


class Dimension(BaseModel):
    name: str = Field(description="ontology property, e.g. Job.flsa_status")
    values: list[str]
    source: list[str] = []


class Boundary(BaseModel):
    """The LLM names the stated limit; code derives the test values (limit - step, limit, limit + step)."""
    measure: str
    limit: float = Field(description="the cap or threshold exactly as stated in the FDD")
    filing_status: Optional[str] = Field(None, description="filing status this limit applies to")
    source: list[str] = []
    values: list[float] = Field(default=[], description="filled by code, not by the LLM")

    def expand(self) -> "Boundary":
        step = ontology.load().profile["measures"].get(self.measure, {}).get("step", 0.01)
        self.values = [round(self.limit - step, 2), round(self.limit, 2), round(self.limit + step, 2)]
        return self




class SpecialCase(BaseModel):
    kind: str
    source: list[str] = []
    note: str = ""


class DataPlan(BaseModel):
    fdd_title: str
    data_year: int
    employee_count: int = Field(ge=1, le=500)
    dimensions: list[Dimension]
    boundaries: list[Boundary] = []
    special_cases: list[SpecialCase] = []
    pay_calendars: list[str] = Field(default=[], description="pay group ids whose calendar is generated")
    requirement_map: dict[str, str] = Field(default={}, description="FDD id -> how the plan covers it")
    not_covered: list[str] = Field(default=[], description="FDD ids the plan cannot cover, with reason")



SYSTEM = """You are a payroll test DATA planner. You do not write test cases. You decide what data must exist
so the FDD can be tested, and you answer with one JSON object only.

Rules:
- The FDD is the only source of requirements. KNOWLEDGE BASE CONTEXT explains terms; it is not a requirement.
- Use ONLY dimensions, values, measures and special case kinds listed in GRAPH CONTEXT. Copy names exactly.
  Dimension values are strings exactly as listed (booleans as "true"/"false").
- "boundaries": one entry per LIMIT (cap or threshold) stated in the FDD, with "limit" = the limit exactly as stated
  (e.g. 25000, not 24999.99 or 25000.01). Code creates the just-under / at / just-over values itself.
- When a measure has a different limit per filing status, write one entry per limit and set "filing_status".
  A limit in parentheses such as "(25,000 for MFJ filers)" belongs to that filing status; the limit outside the
  parentheses is the standard one: use "SINGLE" for it. If a measure has only one limit, filing_status is null.
- Map every FDD id (BR-xx, TD-xx, AC-xx) in "requirement_map". If an FDD id cannot be covered with the graph's
  vocabulary, list it in "not_covered" with the reason. Do not invent new names.

JSON shape:
{"fdd_title": str, "data_year": int, "employee_count": int,
 "dimensions": [{"name": "Class.property", "values": [str], "source": ["TD-01"]}],
 "boundaries": [{"measure": str, "limit": number, "filing_status": str|null, "source": [str]}],
 "special_cases": [{"kind": str, "source": [str], "note": str}],
 "pay_calendars": [paygroup_id],
 "requirement_map": {"BR-01": "how covered"}, "not_covered": ["TD-xx: reason"]}"""


def _roundness(v: float) -> int:
    if v != int(v):
        return -1
    n, z = int(v), 0
    while n and n % 10 == 0:
        n, z = n // 10, z + 1
    return z


def normalise(plan: DataPlan) -> list[str]:
    """Merge entries that are the same limit (e.g. 24999.99 / 25000 / 25000.01 listed separately).
    Within one step of each other, same measure and filing status -> keep the roundest value as the limit."""
    notes, kept = [], []
    for b in sorted(plan.boundaries, key=lambda b: -_roundness(b.limit)):
        step = ontology.load().profile["measures"].get(b.measure, {}).get("step", 0.01)
        twin = next((k for k in kept if k.measure == b.measure and k.filing_status == b.filing_status
                     and abs(k.limit - b.limit) <= step * 1.5), None)
        if twin:
            twin.source = sorted(set(twin.source) | set(b.source))
            notes.append(f"{b.measure} {b.limit} merged into limit {twin.limit}")
        else:
            kept.append(b)
    order = {id(b): i for i, b in enumerate(plan.boundaries)}
    plan.boundaries = sorted(kept, key=lambda b: order[id(b)])
    # Several limits for one measure, exactly one without a filing status -> it is the standard limit.
    standard = ontology.load().profile.get("standard_filing_status")
    for m in {b.measure for b in plan.boundaries}:
        entries = [b for b in plan.boundaries if b.measure == m]
        blank = [b for b in entries if b.filing_status is None]
        if standard and len(entries) > 1 and len(blank) == 1                 and standard not in {b.filing_status for b in entries}:
            blank[0].filing_status = standard
            notes.append(f"{m} limit {blank[0].limit} set to standard filing status {standard}")
    return notes


def _in_text(v: float, text: str) -> bool:
    forms = {f"{v:,.2f}", f"{v:.2f}"}
    if v == int(v):
        forms |= {f"{int(v):,}", str(int(v))}
    return any(re.search(r"(?<![\d.,])" + re.escape(f) + r"(?![\d])", text) for f in forms)


def boundary_errors(plan: DataPlan, fdd_text: str | None) -> list[str]:
    """Structural guardrails on boundaries (independent of the FDD's subject)."""
    errors = []
    per_measure: dict[str, list[Boundary]] = {}
    for b in plan.boundaries:
        per_measure.setdefault(b.measure, []).append(b)
        if fdd_text and not _in_text(b.limit, fdd_text):
            errors.append(f"boundary {b.measure}: limit {b.limit} is not stated in the FDD")
    for m, entries in per_measure.items():
        limits = [e.limit for e in entries]
        if len(set(limits)) != len(limits):
            errors.append(f"measure {m}: limit listed twice {limits}; one entry per limit")
        if len(entries) > 1:
            statuses = [e.filing_status for e in entries]
            if None in statuses or len(set(statuses)) != len(statuses):
                errors.append(f"measure {m} has limits {limits}; each needs a different filing_status, "
                              f"got {statuses}")
    return errors



def validate_against_graph(plan: DataPlan, ctx: GraphContext, fdd_text: str | None = None) -> list[str]:
    errors = boundary_errors(plan, fdd_text)
    dims = {d["name"]: [str(v) for v in d["values"]] for d in ctx.dimensions}
    for d in plan.dimensions:
        if d.name not in dims:
            errors.append(f"dimension {d.name!r} is not in the graph; use one of {sorted(dims)}")
            continue
        bad = [v for v in d.values if v not in dims[d.name]]
        if bad:
            errors.append(f"dimension {d.name}: values {bad} not allowed; allowed {dims[d.name]}")
    measures = {m["name"] for m in ctx.measures}
    statuses = dims.get("TaxData.filing_status", [])
    for b in plan.boundaries:
        if b.measure not in measures:
            errors.append(f"measure {b.measure!r} is not in the graph; use one of {sorted(measures)}")
        if b.filing_status and b.filing_status not in statuses:
            errors.append(f"boundary {b.measure}: filing_status {b.filing_status!r} not in {statuses}")
    kinds = {k["name"] for k in ctx.case_kinds}
    for s in plan.special_cases:
        if s.kind not in kinds:
            errors.append(f"special case {s.kind!r} is not in the graph; use one of {sorted(kinds)}")
    paygroups = [i["key"] for i in ctx.instances.get("PayGroup", [])]
    for pg in plan.pay_calendars:
        if pg not in paygroups:
            errors.append(f"pay calendar for unknown pay group {pg!r}; known {paygroups}")
    return errors


def drop_invalid(plan: DataPlan, ctx: GraphContext, fdd_text: str | None = None) -> tuple[DataPlan, list[str]]:
    """Last line of defence after the repair retry: keep only what the graph allows."""
    dims = {d["name"]: [str(v) for v in d["values"]] for d in ctx.dimensions}
    measures = {m["name"] for m in ctx.measures}
    kinds = {k["name"] for k in ctx.case_kinds}
    paygroups = [i["key"] for i in ctx.instances.get("PayGroup", [])]
    statuses = dims.get("TaxData.filing_status", [])
    dropped = validate_against_graph(plan, ctx, fdd_text)
    plan.dimensions = [Dimension(name=d.name, values=[v for v in d.values if v in dims[d.name]], source=d.source)
                       for d in plan.dimensions if d.name in dims]
    plan.dimensions = [d for d in plan.dimensions if d.values]
    plan.boundaries = [b for b in plan.boundaries if b.measure in measures
                       and (not b.filing_status or b.filing_status in statuses)
                       and (not fdd_text or _in_text(b.limit, fdd_text))]
    plan.special_cases = [s for s in plan.special_cases if s.kind in kinds]
    plan.pay_calendars = [p for p in plan.pay_calendars if p in paygroups]
    return plan, dropped


def _call_llm(messages: list[dict]) -> str:
    from openai import OpenAI
    client = OpenAI(api_key=config.OPENAI_API_KEY, timeout=config.LLM_TIMEOUT, max_retries=2)
    resp = client.chat.completions.create(model=config.LLM_MODEL, temperature=0.2,
                                          response_format={"type": "json_object"}, messages=messages)
    return resp.choices[0].message.content or "{}"


def plan_with_llm(fdd_text: str, ctx: GraphContext, kb_prompt: str) -> tuple[DataPlan, dict]:
    user = (f"FDD (source of truth):\n{fdd_text}\n\n{ctx.to_prompt()}\n\n"
            f"KNOWLEDGE BASE CONTEXT (not requirements):\n{kb_prompt}")
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    meta = {"model": config.LLM_MODEL, "attempts": 0, "repair_errors": [], "dropped": []}
    for attempt in range(2):
        meta["attempts"] = attempt + 1
        raw = _call_llm(messages)
        try:
            plan = DataPlan.model_validate_json(raw)
            meta["normalised"] = normalise(plan)
            errors = validate_against_graph(plan, ctx, fdd_text)
        except ValidationError as e:
            plan, errors = None, [str(e)]
        if not errors:
            return _expand(plan), meta
        meta["repair_errors"] = errors
        messages += [{"role": "assistant", "content": raw},
                     {"role": "user", "content": "Fix these problems and return the full JSON again:\n- "
                                                 + "\n- ".join(errors)}]
    if plan is None:
        raise RuntimeError(f"LLM plan failed schema validation twice: {meta['repair_errors']}")
    plan, meta["dropped"] = drop_invalid(plan, ctx, fdd_text)
    return _expand(plan), meta


def plan_offline(ctx: GraphContext, fdd_text: str | None = None) -> tuple[DataPlan, dict]:
    """Cached plan for the OBBBA FDD, used when no OpenAI key is set. Still validated against the graph."""
    path = config.FIXTURES / "obbba_plan.offline.json"
    plan = DataPlan.model_validate(json.loads(path.read_text(encoding="utf-8")))
    errors = validate_against_graph(plan, ctx, fdd_text)
    if errors:
        raise ValueError(f"offline plan does not match the ontology: {errors}")
    return _expand(plan), {"model": "offline fixture", "attempts": 0, "repair_errors": [], "dropped": []}


def _expand(plan: DataPlan) -> DataPlan:
    for b in plan.boundaries:
        b.expand()
    return plan
