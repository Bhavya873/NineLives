-- Landing speed (touchdown_fall_m_s) of passed and failed runs (docs/run-analysis.md).
-- A run that never landed has none and is left out, as are results from before the
-- landing-speed fix or of unknown age. Runs in DuckDB and is written for Athena.
SELECT
    batch_id,
    stage,
    mode,
    car,
    randomized,
    widened,
    controller,
    success,
    crash_cause,
    count(*) AS landings,
    avg(touchdown_fall_m_s) AS mean_landing_m_s,
    max(touchdown_fall_m_s) AS max_landing_m_s
FROM runs
WHERE touchdown_fall_m_s IS NOT NULL
    AND before_landing_fix = FALSE
GROUP BY batch_id, stage, mode, car, randomized, widened, controller, success, crash_cause
ORDER BY batch_id, stage, mode, car, randomized, widened, controller, success, crash_cause
