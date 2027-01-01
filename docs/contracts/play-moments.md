# Contract: play moments (crashes shared from play)

Agreed with the owner on 2026-12-30. Every part below builds to this. Changing it needs a line in `docs/DECISIONS.md`.

A **moment** is where the car was when it was knocked off balance, before a crash. A player who turns sharing on sends the moments of their crashes. Training on the owner's machine uses them, and the owner approves any new released policy. The game keeps no moment in the browser; practice in the browser was tried and is not in the game (below).

A visitor's moment never changes the shared policy directly.

## The moment

`nl-rules` owns the type (`play_moment.rs`), its checks and its JSON. Python, the server and TypeScript call it or carry the text; none of them parses the physics themselves (CONTRIBUTING.md rule 1).

```json
{"v":1,"physics_hash":"0123456789abcdef","course":"playground","mode":"realistic",
 "wind":{"level":"off","yaw_rad":0.0},"position_m":[0,1,0],"rotation_xyzw":[0,0,0,1],
 "velocity_m_s":[0,0,0],"spin_rad_s":[0,0,0],"air_kg":260.0}
```

- World coordinates and SPEC §4 frames. `course` is `playground` or `flat`: a name, never a course file. `mode` is `realistic` or `arcade`. `air_kg` is ignored with unlimited air.
- It is not a world snapshot. Snapshots are opaque bytes tied to one build, and the server must not decode bytes from strangers.
- It holds no name, account, address, time, device or input history.
- **Checks**, all in one Rust function with an error that names the field: known version, course, mode and wind level; this build's `physics_hash`; finite numbers; a unit rotation (within 1e-3, then normalised); position inside the course's bounds; speed, spin and air inside limits kept in `configs/play.toml`; at most 1 KB; no unknown fields.
- **Id:** the existing `text_hash` of the canonical JSON the Rust type writes. The same moment always has the same id.
- **Canonical values,** set when a moment is captured and again when it is read, so that moments a replay cannot tell apart share an id and never sit on both sides of a split:
  - `air_kg` is the mode's tank capacity when that mode has unlimited air (Arcade), where nothing reads the tank. It is still checked first.
  - `wind.yaw_rad` is 0 with the wind off, where there is no speed or gust.
  - `rotation_xyzw` and its negative are one rotation: the first non-zero part, `w` first, then `x`, `y`, `z`, is positive.
  - `-0.0` is written `0.0`.

## Replaying a moment

`Episode::start_from_moment` places the car as the moment says and runs it hands-off (no driver input) under the ordinary landing goal, time limit and crash rules. The episode's seed comes from the moment's id, so a moment always replays the same way.

The valves start closed and the driver's later inputs are not replayed, so this is the same start, not a copy of the player's crash. Text shown to people must not claim more.

A moment is **useful** if, flown by the shipped Hybrid, it fails and the AI had the nozzles at some point. If only PD flew, training the policy cannot help.

## Practice in the browser

`crates/nl-practice` holds the learner: plain Rust, seeded, no browser types, tested and measured natively.

- It changes only the policy's last layer, by small seeded random changes, and keeps what scores better. A different simple method is allowed if the experiment shows it is better.
- Moments are split into practice and held-out by id. A moment is never in both; neither are its nudged copies.
- **A new version replaces the current one only if** it saves more held-out cases, and it saves no fewer of a fixed set of ordinary Stage A and F starts. Fine-tuned policies forget; this is the guard.
- One `step` does a bounded amount of work, so a worker can stop at any time.
- `results/practice_gain.json` records the gain, the ordinary-start change and the time for at least 5 seeds. **If practice does not give a real gain, the feature ships switched off and the docs say why.**

**Result, 2026-12-30: no real gain, so it is not in the game.** `nl-practice` and its experiment stay for a later try. The wasm binding, the stored crashes and the policy controls are left out: a player gets no control that does nothing, and the browser keeps no crash that nobody uses. Before any retry, fix the guard: 300 ordinary starts let through versions that lose up to 11 of 1,000 Stage A starts.

## Sharing

- **Off until the player turns it on.** The choice sits beside one plain sentence saying what is sent. It can be turned off at any time, and turning it off in one tab turns it off in every tab.
- `crates/nl-moments` is a small server with its own container. The game's own site stays static, and nginx forwards `/api/` to the server when `MOMENTS_UPSTREAM` is set. If the server is missing or down, the game is unaffected and the sharing choice is hidden, unless sharing is already on: then it stays, so the player can turn it off.

| Route | Who | Does |
|---|---|---|
| `GET /api/health` | anyone | `ok`, so the game knows sharing is available |
| `POST /api/moments` | players | body: one moment. 201 stored, 200 already known, 422 with the failed check or "not useful", 413 too large, 429 too many, 507 full |
| `GET /api/moments` | owner, `Authorization: Bearer $MOMENTS_TOKEN` | every stored moment, one per line |

- The server runs the moment and stores only useful ones. That keeps out moments nothing could be learned from, not a sender who makes valid, useful, distinct ones on purpose: one person can fill the store in hours. The limit bounds the disk, and the owner looks at the moments before training on them. A request may take a bounded amount of simulation, and few run at once.
- Storage is one append-only JSON Lines file on a volume, with a fixed limit on the number of moments. A write is on disk before the reply. A half-written last line after a crash is dropped at start, with a log line.
- No address is stored or logged by the server. nginx keeps request-rate counters in memory only and does not log `/api/`.
- Without `MOMENTS_TOKEN` the server refuses to start.

## Training on shared moments

- `python -m ninelives.pull_moments` downloads the moments to a local, ignored file. The token comes from the environment and is never printed.
- A training config may name a moments file and the share of episodes that start from it. Without it, training is exactly as before.
- Moments are split into training and held-out by id. The held-out ones make one extra eval cell, `play`, and are never trained on.
- A candidate must pass the existing keep rule over the ordinary cells and `play`. Nothing replaces `models/policy.json`: the owner reads the report and decides.
