# Clean landing examples

A **clean landing** is a run that landed (SPEC §9.5) and also kept every limit below
([TECHNICAL.md §8](TECHNICAL.md)). The 24 endings are the ones the landing rule is tested
with (`python/tests/staged_endings.py`). An ending is either flown on the car in MuJoCo or
made by hand: states the rules are fed directly, which no physics flew and which need not
be possible. A picture shows only where the car is, so the speeds and body contacts a
hand-made ending tells the rules of cannot be seen in it.

Each picture shows the start, the touch and the end. The touch is the first contact after
the car was in the air.

This page is made by `python python/tests/landing_examples.py`; do not edit it.

## Limits

| Limit | A clean landing has | Source |
|---|---|---|
| Hard landing | no wheel's suspension reaches 0.95 compression | `vehicle.toml` `events.hard_landing_compression` |
| Heading error | up to 30°; none to judge passes | `scenarios.toml` `episode.max_landing_heading_error_deg` |
| Body or roof | touches nothing | No number: any touch counts |
| Spin at touchdown | up to 1.5 rad/s; no flight passes | `vehicle.toml` `events.save_max_spin_rad_s`. **Proposed.** No limit for spin at touchdown exists; this one was made for a car at rest. |
| Settle time | up to 2.8 s; never settled fails | **Proposed.** The 95th percentile (nearest rank) of PD's settle times, counted from the landing (from the first contact in a run with no flight), on the landings that keep the other limits: reported car, Limited air, Stages A and F pooled, seeds 28,740,000 to 28,740,999, rounded up to 0.1 s (python -m ninelives.measure_clean_landings --settle-limit). |

Settle time here counts from the landing, or from the first contact in a run with no flight, so the drop a driven car starts with, its drive and its jump are left out. The limit rejects 21 of PD's 831 landings on Stage A and 35 of PD's 69 landings on Stage F ([results/clean_landings.json](../results/clean_landings.json)).

## Endings

### Level drop from 1 m

`level_1_m_drop`, Stage A, flown on the car in MuJoCo.

![Level drop from 1 m: start, touch and end](images/landing-examples/level_1_m_drop.png)

- Landing verdict: landed (`success`)
- Clean landing: yes
- Why: it landed and keeps every limit
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.00 s

### Drop from 3.1 m that bottoms out the springs

`springs_bottom_out`, Stage A, flown on the car in MuJoCo.

![Drop from 3.1 m that bottoms out the springs: start, touch and end](images/landing-examples/springs_bottom_out.png)

- Landing verdict: landed (`success`)
- Clean landing: no
- Why: it breaks: hard landing, body or roof touched
- Measures: hard landings 1; heading error none; body or roof touched yes; spin at touchdown 0.01 rad/s; settle time from the landing 0.44 s

### Body corner first at 5.9 m/s

`body_corner_at_5_9_m_s`, Stage A, flown on the car in MuJoCo.

![Body corner first at 5.9 m/s: start, touch and end](images/landing-examples/body_corner_at_5_9_m_s.png)

- Landing verdict: landed (`success`)
- Clean landing: no
- Why: it breaks: body or roof touched
- Measures: hard landings 0; heading error none; body or roof touched yes; spin at touchdown 0.00 rad/s; settle time from the landing 0.62 s

### Underbody scrape at 3.5 m/s

`underbody_scrape_at_3_5_m_s`, Stage A, **hand-made states**.

![Underbody scrape at 3.5 m/s: start, touch and end](images/landing-examples/underbody_scrape_at_3_5_m_s.png)

- Landing verdict: landed (`success`)
- Clean landing: no
- Why: it breaks: body or roof touched
- Measures: hard landings 0; heading error none; body or roof touched yes; spin at touchdown 0.00 rad/s; settle time from the landing 0.01 s

### One wheel down first

`one_wheel_corner_first`, Stage A, flown on the car in MuJoCo.

![One wheel down first: start, touch and end](images/landing-examples/one_wheel_corner_first.png)

- Landing verdict: landed (`success`)
- Clean landing: yes
- Why: it landed and keeps every limit
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.13 s

### Hold begins 1.05 s before time runs out

`hold_starts_1_05_s_before_the_limit`, Stage A, **hand-made states**.

![Hold begins 1.05 s before time runs out: start, touch and end](images/landing-examples/hold_starts_1_05_s_before_the_limit.png)

- Landing verdict: landed (`success`)
- Clean landing: yes
- Why: it landed and keeps every limit
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.00 s

### Hold broken once, then kept

`hold_broken_once_then_held`, Stage A, **hand-made states**.

![Hold broken once, then kept: start, touch and end](images/landing-examples/hold_broken_once_then_held.png)

- Landing verdict: landed (`success`)
- Clean landing: yes
- Why: it landed and keeps every limit
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.51 s

### Level drop with an empty tank

`empty_tank_level_drop`, Stage A, flown on the car in MuJoCo.

![Level drop with an empty tank: start, touch and end](images/landing-examples/empty_tank_level_drop.png)

- Landing verdict: landed (`success`)
- Clean landing: yes
- Why: it landed and keeps every limit
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.00 s

### Parked and asking for thrust

`parked_asking_for_thrust`, Stage A, flown on the car in MuJoCo. The car starts on the ground.

![Parked and asking for thrust: start, touch and end](images/landing-examples/parked_asking_for_thrust.png)

- Landing verdict: landed (`success`)
- Clean landing: yes
- Why: it landed and keeps every limit
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.00 s

### Stage A jump landed 31° off its heading

`stage_a_lands_turned_31_degrees`, Stage A, **hand-made states**.

![Stage A jump landed 31° off its heading: start, touch and end](images/landing-examples/stage_a_lands_turned_31_degrees.png)

- Landing verdict: landed (`success`)
- Clean landing: no
- Why: it breaks: heading error
- Measures: hard landings 0; heading error 31.00°; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 1.00 s

### Rolled past 100° for 1.9 s, then parked

`past_100_degrees_for_1_9_s`, Stage B, **hand-made states**.

![Rolled past 100° for 1.9 s, then parked: start, touch and end](images/landing-examples/past_100_degrees_for_1_9_s.png)

- Landing verdict: landed (`success`)
- Clean landing: yes
- Why: it landed and keeps every limit
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.00 s

### Stage F jump landed 29° off its heading

`stage_f_lands_turned_29_degrees`, Stage F, **hand-made states**.

![Stage F jump landed 29° off its heading: start, touch and end](images/landing-examples/stage_f_lands_turned_29_degrees.png)

- Landing verdict: landed (`success`)
- Clean landing: yes
- Why: it landed and keeps every limit
- Measures: hard landings 0; heading error 29.00°; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.00 s

### Body corner first at 6.1 m/s

`body_corner_at_6_1_m_s`, Stage A, flown on the car in MuJoCo.

![Body corner first at 6.1 m/s: start, touch and end](images/landing-examples/body_corner_at_6_1_m_s.png)

- Landing verdict: not landed (`hard_impact`)
- Clean landing: no
- Why: it did not land: crashed, hitting too hard
- Measures: hard landings 0; heading error none; body or roof touched yes; spin at touchdown 0.00 rad/s; settle time from the landing never settled

### Underbody hit at 6.1 m/s

`underbody_hit_at_6_1_m_s`, Stage A, **hand-made states**.

![Underbody hit at 6.1 m/s: start, touch and end](images/landing-examples/underbody_hit_at_6_1_m_s.png)

- Landing verdict: not landed (`hard_impact`)
- Clean landing: no
- Why: it did not land: crashed, hitting too hard
- Measures: hard landings 0; heading error none; body or roof touched yes; spin at touchdown 0.00 rad/s; settle time from the landing never settled

### Body corner first at 9 m/s

`one_body_corner_first_fast`, Stage A, flown on the car in MuJoCo.

![Body corner first at 9 m/s: start, touch and end](images/landing-examples/one_body_corner_first_fast.png)

- Landing verdict: not landed (`hard_impact`)
- Clean landing: no
- Why: it did not land: crashed, hitting too hard
- Measures: hard landings 0; heading error none; body or roof touched yes; spin at touchdown 0.00 rad/s; settle time from the landing never settled

### Slow touch on the roof

`slow_touch_on_the_roof`, Stage A, flown on the car in MuJoCo.

![Slow touch on the roof: start, touch and end](images/landing-examples/slow_touch_on_the_roof.png)

- Landing verdict: not landed (`upside_down`)
- Clean landing: no
- Why: it did not land: crashed, its roof touching while upside down
- Measures: hard landings 0; heading error none; body or roof touched yes; spin at touchdown 0.00 rad/s; settle time from the landing never settled

### Stays on its side

`stays_on_its_side`, Stage B, flown on the car in MuJoCo.

![Stays on its side: start, touch and end](images/landing-examples/stays_on_its_side.png)

- Landing verdict: not landed (`timed_out`)
- Clean landing: no
- Why: it did not land: the time ran out
- Measures: hard landings 0; heading error none; body or roof touched yes; spin at touchdown 0.00 rad/s; settle time from the landing never settled

### Rolled past 100° for 2.1 s

`past_100_degrees_for_2_1_s`, Stage A, **hand-made states**. The car never touches.

![Rolled past 100° for 2.1 s: start, touch and end](images/landing-examples/past_100_degrees_for_2_1_s.png)

- Landing verdict: not landed (`stuck`)
- Clean landing: no
- Why: it did not land: crashed, stuck tipped over for too long
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown no flight; settle time from the landing never settled

### One wheel held up by thrust

`one_wheel_held_up_by_thrust`, Stage A, **hand-made states**. The car starts on the ground.

![One wheel held up by thrust: start, touch and end](images/landing-examples/one_wheel_held_up_by_thrust.png)

- Landing verdict: not landed (`timed_out`)
- Clean landing: no
- Why: it did not land: the time ran out
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing never settled

### Hold broken with under 1 s left

`hold_broken_once_with_under_1_s_left`, Stage A, **hand-made states**.

![Hold broken with under 1 s left: start, touch and end](images/landing-examples/hold_broken_once_with_under_1_s_left.png)

- Landing verdict: not landed (`timed_out`)
- Clean landing: no
- Why: it did not land: the time ran out
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.71 s

### Hold begins 0.95 s before time runs out

`hold_starts_0_95_s_before_the_limit`, Stage A, **hand-made states**.

![Hold begins 0.95 s before time runs out: start, touch and end](images/landing-examples/hold_starts_0_95_s_before_the_limit.png)

- Landing verdict: not landed (`timed_out`)
- Clean landing: no
- Why: it did not land: the time ran out
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.00 s

### Spinning on its wheels, thrusters on

`spinning_on_its_wheels_thrusters_firing`, Stage A, **hand-made states**. The car starts on the ground.

![Spinning on its wheels, thrusters on: start, touch and end](images/landing-examples/spinning_on_its_wheels_thrusters_firing.png)

- Landing verdict: not landed (`timed_out`)
- Clean landing: no
- Why: it did not land: the time ran out
- Measures: hard landings 0; heading error none; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing never settled

### Empty tank, lands on the roof

`empty_tank_lands_on_the_roof`, Stage A, flown on the car in MuJoCo.

![Empty tank, lands on the roof: start, touch and end](images/landing-examples/empty_tank_lands_on_the_roof.png)

- Landing verdict: not landed (`upside_down`)
- Clean landing: no
- Why: it did not land: crashed, its roof touching while upside down
- Measures: hard landings 0; heading error none; body or roof touched yes; spin at touchdown 0.00 rad/s; settle time from the landing never settled

### Stage F jump landed 31° off its heading

`stage_f_lands_turned_31_degrees`, Stage F, **hand-made states**.

![Stage F jump landed 31° off its heading: start, touch and end](images/landing-examples/stage_f_lands_turned_31_degrees.png)

- Landing verdict: not landed (`bad_landing`)
- Clean landing: no
- Why: it did not land: landed too far off its heading
- Measures: hard landings 0; heading error 31.00°; body or roof touched no; spin at touchdown 0.00 rad/s; settle time from the landing 0.00 s
