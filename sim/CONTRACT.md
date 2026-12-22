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
  `HELDOUT.sha256` and checked by a test. Nothing may be tuned on F2 output.

## Probes

When enabled, every `probe_every`-th trial the simulator also gives the learner one fixed procedural
probe item (fixed level and seed list, the same for every learner). Probe responses are logged with
`probe = 1` and **never** reach the dispatcher, the staircase or (in Phase 2) the gate. The probes in
this phase are evaluation probes. Anchoring probes for Phase 2 will be a separate set.

## Analysis (`sim/analysis.py`)

The progress signals are rolling accuracy on served items, the served controller level and probe
accuracy, each against true ability. Slopes are per user after a warm-up, then averaged with a
bootstrap CI across users. A signal counts as **flat** only if its CI lies inside the pre-specified
negligible band, **±0.02 accuracy per 100 trials** (and ±0.05 controller level per 100 trials). The
flatline finding is a reported outcome, never a test that must pass.

## Phase 2 will add

Template identity on every response (source, template version), LLM variants injected through
`Dispatcher.offer()`, the LLTM fit, Elo and parallel Elo on cells, and the equivalence gate.
