# FDD: OBBBA "No Tax on Tips" and "No Tax on Overtime" - Test Data Readiness (US Payroll, Tax Year 2026)

## 1. Purpose
The One Big Beautiful Bill Act (OBBBA) creates two federal income-tax deductions for tax years 2025-2028:
qualified tips and qualified overtime compensation. Payroll must track and report qualified amounts
separately so employees can claim the deduction. This FDD defines the data needed to test that
payroll handles every eligibility combination for pay year 2026.

## 2. Scope
- Pay groups: BW1 (biweekly) and SM1 (semimonthly). Pay calendars for all 2026 check dates.
- Earning codes: REG (regular), OT (overtime), TIPS (cash and charged tips).
- Employee job data: job code, SOC code of the job code, FLSA status, pay group, department, location.
- Employee tax data: federal filing status and projected modified adjusted gross income (MAGI).

Out of scope: state taxes, W-2 form layout, payroll calculation engine.

## 3. Business rules
- **BR-01** Qualified overtime is only the premium portion of overtime paid under FLSA section 7.
  Only employees whose job FLSA status is NONEXEMPT can have qualified overtime.
  Overtime paid to an EXEMPT job is tracked but is not qualified.
- **BR-02** Qualified tips are only tips received in an occupation that customarily received tips.
  A job is a tipped occupation when its job code's SOC code is flagged as tipped in the SOC taxonomy.
  Tips paid to a job in a non-tipped occupation are tracked but are not qualified.
- **BR-03** The qualified tips deduction is capped at 25,000 per return per year.
- **BR-04** The qualified overtime deduction is capped at 12,500 per year (25,000 for MFJ filers).
- **BR-05** Both deductions phase out when MAGI exceeds 150,000 (300,000 for MFJ filers).
  The deduction is reduced by 100 for each 1,000 of MAGI over the threshold.
- **BR-06** Employees with filing status MFS (married filing separately) are not eligible for either deduction.
- **BR-07** An employee can hold more than one job (employee record). Eligibility is decided per job.
- **BR-08** Every job must belong to exactly one pay group, and earnings are entered per pay period of that
  pay group's 2026 pay calendar.

## 4. Test data requirements
- **TD-01** Create 20 employees that together cover every pair of: FLSA status, tipped / non-tipped SOC,
  filing status, and pay group.
- **TD-02** Annual tips must include amounts exactly at the cap, just under and just over (24,999.99 / 25,000.00 / 25,000.01).
- **TD-03** Annual overtime premium must include amounts at the single cap and the MFJ cap boundaries
  (12,499.99 / 12,500.00 / 12,500.01 and 25,000.00 / 25,000.01).
- **TD-04** Projected MAGI must include values at and just over each phase-out threshold
  (150,000 / 150,001 and 300,000 / 300,001).
- **TD-05** Include at least one employee with two jobs where only one job is tipped.
- **TD-06** Include negative data: tips on a non-tipped job, overtime on an exempt job, an MFS filer with tips and overtime.
- **TD-07** Generate pay calendars for BW1 and SM1 for 2026 through the pay calendar API.
- **TD-08** All data is created through the APIs and verified in the database.

## 5. Acceptance
- **AC-01** Database row counts match the generated data set.
- **AC-02** No referential errors: every job has a valid job code, pay group, department and location.
- **AC-03** Every combination and boundary in TD-01..TD-06 is present in the database.
