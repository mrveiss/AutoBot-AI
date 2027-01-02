---
type: feature
scope: backend
issue: 18432
---
Routines can now be scheduled in any time zone, on the last day or a named weekday of a month, or once at a date and time. A day 29-31 schedule picked in the schedule picker runs on the last day of shorter months, and the next runs shown are computed by the server that runs them. A time skipped by daylight saving runs an hour later; a time that occurs twice runs once. Existing routines keep their UTC schedule. A company owner can set a default time zone in Company settings; new schedules start in it. A one-off that has run cannot be resumed without a new time.
