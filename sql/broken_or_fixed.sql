-- Runs that one batch passes and another fails, seed by seed (docs/run-analysis.md).
-- Parameters: the baseline's batch_id, then the candidate's. A seed whose two runs did
-- not have the same stage, mode, draws, physics, car and MuJoCo version says "not
-- comparable". scenarios.toml, which draws each run's start, is known from a report's
-- scenarios_hash or, for an older report, from recordings: a batch's runs share the hash of
-- any that has one, and it cannot be checked against a batch with neither. Runs in DuckDB
-- and is written for Athena.
WITH baseline AS (
    SELECT *, max(generator_config_hash) OVER () AS scenarios_hash
    FROM runs
    WHERE batch_id = ?
),
candidate AS (
    SELECT *, max(generator_config_hash) OVER () AS scenarios_hash
    FROM runs
    WHERE batch_id = ?
),
pairs AS (
    SELECT
        baseline.seed AS seed,
        CASE
            WHEN baseline.stage <> candidate.stage
                OR baseline.mode <> candidate.mode
                OR baseline.widened <> candidate.widened
                OR baseline.randomized <> candidate.randomized
                OR baseline.physics_hash <> candidate.physics_hash
                OR baseline.car_model_hash <> candidate.car_model_hash
                OR baseline.mujoco_version <> candidate.mujoco_version
                -- Null, so no difference, if either batch has no hash.
                OR baseline.scenarios_hash <> candidate.scenarios_hash
                THEN 'not comparable'
            WHEN baseline.success AND NOT candidate.success THEN 'broken'
            WHEN candidate.success AND NOT baseline.success THEN 'fixed'
        END AS verdict,
        baseline.crash_cause AS baseline_crash_cause,
        candidate.crash_cause AS candidate_crash_cause
    FROM baseline
    JOIN candidate ON baseline.seed = candidate.seed
)
SELECT seed, verdict, baseline_crash_cause, candidate_crash_cause
FROM pairs
WHERE verdict IS NOT NULL
ORDER BY seed
