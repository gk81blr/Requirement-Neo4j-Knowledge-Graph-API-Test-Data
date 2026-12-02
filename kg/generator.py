"""Deterministic data generator: validated DataPlan -> rows per ontology class.

1. pairwise (all-pairs) combinations of the plan dimensions -> one employee + job per row
2. extra rows are chosen to give every boundary value an eligible job
3. boundary values and special cases are placed on eligible jobs
4. annual measure amounts are spread over the pay periods of the job's pay group (cent exact)
No randomness: the same plan always gives the same data.
"""
from __future__ import annotations

import datetime as dt
import itertools

from kg import ontology, paycal
from kg.planner import DataPlan

FIRST = ["Ava", "Ben", "Cara", "Dev", "Ena", "Finn", "Gia", "Hal", "Ira", "Jo", "Kai", "Lena",
         "Milo", "Nia", "Omar", "Pia", "Quin", "Rhea", "Sam", "Tara", "Uma", "Vik", "Wes", "Xena"]
LAST = ["Testa", "Datum", "Fixture", "Mockley", "Stubbs", "Sample", "Probe", "Vector",
        "Graphson", "Nodeman", "Edgely", "Rowan"]
DEPT_BY_SOC_MAJOR = {"35": "FNB", "39": "SAL", "13": "FIN", "43": "OPS"}


def _pairwise(dims: list[tuple[str, list[str]]]) -> tuple[list[dict], list[dict]]:
    """Greedy all-pairs. Returns (rows covering every pair, unused combinations in order)."""
    names = [n for n, _ in dims]
    product = [dict(zip(names, combo)) for combo in itertools.product(*[v for _, v in dims])]
    uncovered = {((a, va), (b, vb)) for (a, av), (b, bv) in itertools.combinations(dims, 2)
                 for va in av for vb in bv}

    def gain(row):
        return sum(1 for (a, b) in itertools.combinations(names, 2) if ((a, row[a]), (b, row[b])) in uncovered)

    chosen = []
    while uncovered:
        best = max(product, key=gain)
        chosen.append(best)
        product.remove(best)
        for a, b in itertools.combinations(names, 2):
            uncovered.discard(((a, best[a]), (b, best[b])))
    return chosen, product


def _eligible(job: dict, tax: dict, measure: str, eligible: str, filing: str | None) -> bool:
    if filing and tax["filing_status"] != filing:
        return False
    if not filing and measure != "projected_magi" and tax["filing_status"] == "MFS":
        return False  # keep cap boundaries on filers who can claim the deduction
    return {"tipped": job["_tipped"], "nonexempt": job["flsa_status"] == "NONEXEMPT", "any": True}[eligible]


def generate(plan: DataPlan, load_order: list[str]) -> dict:
    ont = ontology.load()
    measures = ont.profile["measures"]
    year = plan.data_year
    warnings: list[str] = []
    targets: list[dict] = []

    soc = {r["soc_code"]: r for r in ont.instances("SOC")}
    jobcodes = ont.instances("JobCode")
    tipped_codes = [j for j in jobcodes if soc[j["soc_code"]]["tipped"]]
    plain_codes = [j for j in jobcodes if not soc[j["soc_code"]]["tipped"]]
    paygroups = {p["paygroup_id"]: p for p in ont.instances("PayGroup")}
    locations = [l["location_id"] for l in ont.instances("Location")]

    # ---- 1. combinations ----------------------------------------------------
    dims = [(d.name, d.values) for d in plan.dimensions]
    rows, spare = _pairwise(dims)
    if len(rows) > plan.employee_count:
        warnings.append(f"pairwise needs {len(rows)} employees, more than the planned {plan.employee_count}")

    demands = [(b.measure, v, b.filing_status) for b in plan.boundaries for v in b.values]

    def row_view(r: dict) -> tuple[dict, dict]:
        job = {"_tipped": r.get("SOC.tipped", "false") == "true",
               "flsa_status": r.get("Job.flsa_status", "NONEXEMPT")}
        tax = {"filing_status": r.get("TaxData.filing_status", "SINGLE")}
        return job, tax

    def can_take(r: dict, taken: set) -> list[int]:
        job, tax = row_view(r)
        hit, used = [], set(taken)
        for i, (m, _, f) in enumerate(demands):
            if i in claimed or m in used:
                continue
            if _eligible(job, tax, m, measures[m]["eligible"], f):
                hit.append(i)
                used.add(m)
        return hit

    claimed: set[int] = set()
    claims: list[list[int]] = []
    for r in rows:
        hit = can_take(r, set())
        claimed.update(hit)
        claims.append(hit)
    pool = list(spare)
    while len(rows) < plan.employee_count and pool:
        best = max(pool, key=lambda r: len(can_take(r, set())))
        pool.remove(best)
        hit = can_take(best, set())
        claimed.update(hit)
        rows.append(best)
        claims.append(hit)
        if not pool and len(rows) < plan.employee_count:
            pool = [dict(r) for r in rows]  # more employees than combinations: repeat
    for i, d in enumerate(demands):          # still unclaimed -> one extra employee each
        if i not in claimed:
            m, v, f = d
            r = dict(rows[0])
            if measures[m]["eligible"] == "tipped":
                r["SOC.tipped"] = "true"
            if measures[m]["eligible"] == "nonexempt":
                r["Job.flsa_status"] = "NONEXEMPT"
            r["TaxData.filing_status"] = f or "SINGLE"
            rows.append(r)
            claims.append([i])
            claimed.add(i)
            warnings.append(f"added an extra employee for boundary {m}={v}")

    # ---- 2. employees, jobs, tax data ------------------------------------------
    employees, jobs, taxes = [], [], []
    amounts: dict[tuple[str, int], dict[str, float]] = {}
    tip_i = plain_i = 0

    def make_job(emplid: str, rcd: int, i: int, tipped: bool, flsa: str, paygroup: str) -> dict:
        nonlocal tip_i, plain_i
        if tipped:
            jc = tipped_codes[tip_i % len(tipped_codes)]; tip_i += 1
        else:
            jc = plain_codes[plain_i % len(plain_codes)]; plain_i += 1
        hourly = flsa == "NONEXEMPT"
        return {"emplid": emplid, "empl_rcd": rcd, "jobcode": jc["jobcode"],
                "dept_id": DEPT_BY_SOC_MAJOR.get(jc["soc_code"][:2], "OPS"),
                "location_id": locations[i % len(locations)], "paygroup_id": paygroup,
                "flsa_status": flsa, "comp_frequency": "HOURLY" if hourly else "ANNUAL",
                "comp_rate": round((12.50 + i * 0.25) if (hourly and tipped) else (22.0 + i * 0.5) if hourly
                                   else 55000 + i * 2500, 2),
                "std_hours": 40, "_tipped": tipped}

    for i, r in enumerate(rows):
        emplid = f"KU{i + 1:04d}"
        employees.append({"emplid": emplid, "first_name": FIRST[i % len(FIRST)],
                          "last_name": LAST[i % len(LAST)] + ("" if i < len(LAST) else str(i // len(LAST))),
                          "hire_date": (dt.date(2018, 1, 15) + dt.timedelta(days=97 * i)).isoformat()})
        job = make_job(emplid, 0, i, r.get("SOC.tipped", "false") == "true",
                       r.get("Job.flsa_status", "NONEXEMPT"),
                       r.get("Job.paygroup_id", next(iter(paygroups))))
        for name, value in r.items():          # any other Job.* dimension is copied as is
            c, p = name.split(".")
            if c == "Job" and p in job:
                job[p] = value
        jobs.append(job)
        annual = job["comp_rate"] * 2080 if job["comp_frequency"] == "HOURLY" else job["comp_rate"]
        taxes.append({"emplid": emplid, "tax_year": year,
                      "filing_status": r.get("TaxData.filing_status", "SINGLE"),
                      "projected_magi": round(annual + 5000, 2)})
        a = amounts.setdefault((emplid, 0), {})
        if job["_tipped"]:
            a["annual_tips"] = 6000 + i * 350
        if job["flsa_status"] == "NONEXEMPT":
            a["annual_ot_premium"] = 1500 + i * 120

    job_by_key = {(j["emplid"], j["empl_rcd"]): j for j in jobs}
    tax_by_emp = {t["emplid"]: t for t in taxes}

    # ---- 3. boundaries ----------------------------------------------------------
    for i, hit in enumerate(claims):
        emplid = f"KU{i + 1:04d}"
        for d in hit:
            m, v, f = demands[d]
            src = next(b.source for b in plan.boundaries if b.measure == m and v in b.values)
            if m == "projected_magi":
                tax_by_emp[emplid]["projected_magi"] = v
            else:
                amounts[(emplid, 0)][m] = v
            targets.append({"type": "boundary", "measure": m, "value": v, "emplid": emplid, "empl_rcd": 0,
                            "filing_status": tax_by_emp[emplid]["filing_status"], "source": src})
    boundary_jobs = {(t["emplid"], t["empl_rcd"]) for t in targets}

    # ---- 4. special cases ---------------------------------------------------------
    def free(pred):
        return next((j for j in jobs if (j["emplid"], j["empl_rcd"]) not in boundary_jobs and pred(j)), None)

    used: set[str] = set()
    for case in plan.special_cases:
        j = None
        if case.kind == "multi_job_mixed_tipped":
            j = free(lambda j: not j["_tipped"] and j["emplid"] not in used)
            if j:
                second = make_job(j["emplid"], 1, len(jobs), True, "NONEXEMPT", j["paygroup_id"])
                jobs.append(second)
                amounts[(j["emplid"], 1)] = {"annual_tips": 4200}
        elif case.kind == "tips_on_non_tipped":
            j = free(lambda j: not j["_tipped"] and j["emplid"] not in used)
            if j:
                amounts.setdefault((j["emplid"], j["empl_rcd"]), {})["annual_tips"] = 3000
        elif case.kind == "ot_on_exempt":
            j = free(lambda j: j["flsa_status"] == "EXEMPT" and j["emplid"] not in used)
            if j:
                amounts.setdefault((j["emplid"], j["empl_rcd"]), {})["annual_ot_premium"] = 1800
        elif case.kind == "mfs_with_tips_and_ot":
            j = free(lambda j: j["_tipped"] and j["flsa_status"] == "NONEXEMPT"
                     and tax_by_emp[j["emplid"]]["filing_status"] == "MFS")
            if not j:  # give an MFS employee a second, tipped non-exempt job
                base = free(lambda j: tax_by_emp[j["emplid"]]["filing_status"] == "MFS" and j["emplid"] not in used)
                if base:
                    j = make_job(base["emplid"], 1, len(jobs), True, "NONEXEMPT", base["paygroup_id"])
                    jobs.append(j)
            if j:
                a = amounts.setdefault((j["emplid"], j["empl_rcd"]), {})
                a.setdefault("annual_tips", 5000)
                a.setdefault("annual_ot_premium", 2000)
        else:
            warnings.append(f"special case {case.kind} has no generator")
            continue
        if not j:
            warnings.append(f"no job available for special case {case.kind}")
            continue
        used.add(j["emplid"])
        targets.append({"type": "case", "kind": case.kind, "emplid": j["emplid"], "source": case.source})

    # ---- 5. earnings entries per pay period --------------------------------------
    entries = []
    code_for = {"annual_tips": "TIPS", "annual_ot_premium": "OT"}
    for (emplid, rcd), meas in sorted(amounts.items()):
        job = next(j for j in jobs if j["emplid"] == emplid and j["empl_rcd"] == rcd)
        pg = paygroups[job["paygroup_id"]]
        periods = paycal.periods(pg["paygroup_id"], pg["frequency"], year)
        hourly = job["comp_rate"] if job["comp_frequency"] == "HOURLY" else job["comp_rate"] / 2080
        for m, total in meas.items():
            if not total or m not in code_for:
                continue
            cents = round(total * 100)
            per, rest = divmod(cents, len(periods))
            for n, p in enumerate(periods):
                amt = (per + (rest if n == len(periods) - 1 else 0)) / 100
                code = code_for[m]
                entries.append({"entry_id": f"{emplid}-{rcd}-{code}-{n + 1:02d}", "emplid": emplid,
                                "empl_rcd": rcd, "period_id": p["period_id"], "earn_code": code,
                                "hours": round(amt / (0.5 * hourly), 2) if code == "OT" else 0, "amount": amt})

    # ---- 6. assemble in load order --------------------------------------------------
    for j in jobs:
        j.pop("_tipped", None)
    data = {"Employee": employees, "Job": jobs, "TaxData": taxes, "EarningEntry": entries}
    out_rows: dict[str, list[dict]] = {}
    actions = []
    for cls in load_order:
        if ont.classes[cls].action == "generate_pay_calendar":
            for pg in plan.pay_calendars or list(paygroups):
                actions.append({"class": cls, "action": "generate_pay_calendar", "paygroup_id": pg, "year": year})
            continue
        if cls in data:
            out_rows[cls] = data[cls]
        else:
            inst = ont.instances(cls)
            if cls == "SOC":  # parents before children (BROADER self reference)
                inst = sorted(inst, key=lambda r: r.get("parent_code") is not None)
            out_rows[cls] = inst
    return {"data_year": year, "load_order": load_order, "rows": out_rows, "actions": actions,
            "targets": targets, "warnings": warnings,
            "summary": {c: len(r) for c, r in out_rows.items()}}
