-- Pass rate of every eval batch, by stage and policy (docs/run-analysis.md). PD and Off
-- have no policy, so their policy_hash is null. Runs in DuckDB and is written for Athena.
SELECT
    stage,
    mode,
    car,
    randomized,
    widened,
    controller,
    policy_hash,
    batch_id,
    count(*) AS runs,
    sum(CASE WHEN success THEN 1 ELSE 0 END) AS passed,
    CAST(sum(CASE WHEN success THEN 1 ELSE 0 END) AS double) / count(*) AS pass_rate
FROM runs
GROUP BY stage, mode, car, randomized, widened, controller, policy_hash, batch_id
ORDER BY stage, mode, car, randomized, widened, controller, policy_hash, batch_id
