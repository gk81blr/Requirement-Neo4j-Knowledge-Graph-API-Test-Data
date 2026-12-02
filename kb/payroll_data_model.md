# Payroll data model notes

## Employee and job
An employee (EMPLID) can hold several jobs, each identified by an employee record number (EMPL_RCD 0, 1, ...).
Job data carries the job code, department, location, pay group, FLSA status and compensation. FLSA status is
EXEMPT (salaried, no overtime) or NONEXEMPT (owed overtime over 40 hours a week).

## Job code and SOC
Each job code maps to one Standard Occupational Classification (SOC) code. SOC is a hierarchy: a major group
(for example 35-0000 Food Preparation and Serving) contains detailed occupations (35-3031 Waiters and Waitresses).
Tipped status is a property of the detailed occupation.

## Pay group and pay calendar
A pay group defines pay frequency. Biweekly pay groups have 26 check dates in most years; semimonthly pay groups
have 24 (the 15th and the last day of each month, moved to the previous business day when on a weekend).
Each pay period has a begin date, end date and check date. Earnings are entered per pay period.

## Earning codes
Earning codes are classified by earning type: REGULAR (base pay), PREMIUM (overtime premium) and
SUPPLEMENTAL (tips, bonus). For OBBBA the TIPS and OT earning codes must be reported separately.

## Tax data
Federal tax data holds the filing status (SINGLE, MFJ, MFS, HOH). Projected MAGI is not normally held by payroll;
test data stores it so phase-out boundaries can be tested.
