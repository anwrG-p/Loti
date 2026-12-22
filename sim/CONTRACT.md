# Simulation contract (Phase 1)

This page fixes what the closed-loop simulator models, before any result is looked at. Every
run's `manifest.json` records this file's SHA-256, so a result always names the contract it ran under.

## Scope

- **Schema:** `matrix` only. It is the one LLM-generated schema whose payload is a single item with a
  single response (`dynamic_cache/generators/matrix.py`), so one served task is one trial. `relational`
  (30 trials per payload) is the stretch second schema, in Phase 2.
- **Controller:** Loti's real `Dispatcher` and its real 85% rule (`ExerciseGenerator.apply_85_percent_rule`),
  with the default design prior (no pillar scores, `START_THETA`), the neutral archetype, no worker
  processes (`background=False`, so no LLM pool can fill by accident), a fake clock and a seeded seed source.

## Scales

- **Latent ability** `a`: logits, the simulated learner's truth.
- **Controller level** `θ ∈ [0, 1]`, snapped to 0.1. The dispatcher's IRT-style value is `b_ctrl = 5θ − 2.5`.
  The controller never sees `a`. Because the staircase targets 85% correct, served difficulty settles
  *below* ability (about `a − logit(0.85)` on a well-matched scale), not at it.
- **Radicals** read back from each served payload: `n_vary` (attributes that vary, 1-3), `n_dist`
  (attributes on the harder distribution rule, 0-3) and `n_options` (4 or 6).

## Learners (`sim/learners.py`)

Ability is deterministic given the learner and the trial index. The noise is in the responses only.

- `stationary`: constant ability (the negative control: no true progress).
- `learning`: saturating practice curve, `a0 + G (1 − exp(−t / τ))`.
- `plateau`: `learning` with practice frozen inside one planted window.
- `leap`: `learning` plus a step of planted size at one planted trial.

OU drift, AR(1) day state, fatigue, forgetting and drift-diffusion RTs are deferred until a claim needs them.

## Response families (`sim/families/`)

- **F1 (tuning):** 1PL, `P = σ(a − b(radicals))`, `b` additive in the radicals.
- **F2 (held out):** guessing floor `1 / n_options`, per-item discrimination, and an `n_vary × n_dist`
  interaction that an additive model omits. `f2.py` is sealed: its SHA-256 is committed in
  `HELDOUT.sha256` and checked by a test. Nothing may be tuned on F2 output. A run on F2 is refused
  until `sim/PREREGISTRATION.md` has a `Filed: <url>` line and `f2.py` still matches its hash.

## Probes

When enabled, every `probe_every`-th trial the simulator also gives the learner one fixed procedural
probe item. The set of items (fixed level and seed list) is the same for every learner, and each learner
gets it in their own seeded order, so item difficulty has no shared trend over time. Probe responses are logged with
`probe = 1` and **never** reach the dispatcher, the staircase or (in Phase 2) the gate. The probes in
this phase are evaluation probes. Anchoring probes for Phase 2 will be a separate set.

## Analysis (`sim/analysis.py`)

The progress signals are accuracy on served items, the served controller level and probe accuracy,
each against true ability. A slope is the OLS slope of the trial-by-trial values (correct is 0 or 1, no
rolling window), per user after a warm-up. Slopes are averaged with a bootstrap CI across users. The
negligible band is pre-specified: **±0.02 accuracy per 100 trials** (and ±0.05 controller level per 100
trials). A signal is **flat** if its CI lies inside the band, **changing** if the CI lies wholly outside
it, and **inconclusive** otherwise or with fewer than 20 users. The
flatline finding is a reported outcome, never a test that must pass. For the progress figure, run
`sim.run` with `sim/configs/progress.json` and pass its trial CSV to `sim.analysis`. The resulting
`curves.csv` averages each signal within each user and 40-trial bin, then reports the mean and
standard error across users by preset. Bin ends are exclusive, starting from trial zero.

## Variants and the gate study

The variants are simulated: generated items with a planted difficulty shift, not text from a model.
With `variant_shift` set, the simulator offers AI-style matrix variants through the real
`Dispatcher.offer()`, one in every pool in use that holds none, so nearly every new serve is a variant.
A variant is a generated item with the level's typical radicals and one fake template id. Its success
logit is that of its radicals plus `variant_shift` (positive: easier). Until the template is accepted
the Dispatcher pairs each variant with a matched ordinary item, and the variant's answer does not move
the staircase. `variant_scored` puts the template on the accepted list instead: no pairs, and variants
move the staircase. Rows carry `variant` (0/1) and `pair` (the variant's task id, or empty).

`python -m sim.gate_study` calibrates item shifts to marginal targets -0.64, -0.43, +0.43 and
+0.64 on separate seeds, and includes an unshifted arm. It reuses the Dispatcher pairs within each
replicate and replays the gate with zero ability and difficulty offsets on the first 600 complete
pairs, in completion order with learners running side by side. The outputs include acceptance with
exact binomial bounds, achieved marginal shifts and late served levels for the ungated comparison,
whose variants use the item shift calibrated to +0.43 marginal.

## LLTM recovery

`python -m sim.recovery` fits the LLTM to stationary F1 learners in the closed loop with variants
and probes disabled. It reports recovery of the three radical effects, including fit failures,
bias, model and empirical standard errors, and interval coverage over successful fits. With `--redraw`
the same items get fresh answers, so the difference shows what adaptive selection does to the fit.
