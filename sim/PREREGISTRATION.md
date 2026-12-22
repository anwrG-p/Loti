# Pre-registration (draft): a calibration gate for AI-written task variants

Status: DRAFT, not filed. The held-out response family F2 cannot run until this page is filed and its
address is added on a line of its own, as `sim/families/__init__.py` describes.

This is a simulation study. No person takes part, and no AI-written text is tested: a "variant" here is
a generated matrix item with a planted difficulty shift.

## What is already known

F1, the tuning family, was run before this page was written. All choices below were made knowing its
results. In the full F1 run (seed 20261222, code at `03c751c`, 1,000 runs per shift), the gate accepted
4.8% and 5.0% of templates at marginal shifts of -0.43 and +0.43 (one-sided upper bounds 6.1% and 6.3%),
0.0% and 0.1% at -0.64 and +0.64 (upper bounds 0.3% and 0.5%), and 97.1% with no shift (lower bound
96.1%). F1 would meet all three hypotheses below. Because the gate was tuned on F1, its results are exploratory. **Only the
F2 run confirms or refutes the hypotheses.** F2's code is sealed by a hash (`sim/families/HELDOUT.sha256`)
and no F2 result has been seen.

## Aims

Does the gate keep out templates that are harder or easier than the ordinary items they replace, and
let equivalent ones in, when it runs inside Loti's real task dispatcher?

## Data-generating mechanism

- **Learners:** 60 per run, 15 of each kind in `sim/learners.py` (stationary, learning, plateau, leap).
- **Items:** matrix tasks chosen by the real dispatcher and its 85% staircase.
- **Answers:** family F2 (confirmatory) and F1 (exploratory), described in `sim/CONTRACT.md`.
- **Variants:** paired with an ordinary item of the same radicals, in random order. If no match is found
  in a few tries the variant is served unpaired and does not enter the gate. A variant is answered as if the learner's ability were moved by a constant, the item shift.
- **Planted shifts:** marginal shifts of 0, ±0.43 and ±0.64 logits. The marginal shift is the difference
  between the logits of the two arms' mean true success probability, taken from the simulator (not from
  observed answers) over all 600 pairs, including pairs after the gate has stopped. The item shift that produces each one is found per
  family by bisection on 40 separate calibration runs, whose seeds are never used for evaluation, to
  within 0.005 logits. The
  0 condition is an item shift of exactly 0 and is not calibrated. Hypotheses are judged at these planned
  targets; the marginal shifts reached in the evaluation runs are reported beside them.
- **Run length:** each learner answers about 28 trials, and if a run has fewer than 600 complete pairs
  it is generated again from the start, same seed, with 8 more. Plateaus and leaps are placed as fractions of the run length, so they move with it.
- **Shared data:** within a run, all five shifts use the same pairs and the same random draws for the
  answers. Results at different shifts are therefore not independent.

## The method under test

The paired gate in `calib/gate.py`: two one-sided tests on the difference between variant and ordinary
answers, margin ±0.43 logits, alpha 0.05, looks at 200, 400 and 600 pairs with Lan-DeMets
spending of the O'Brien-Fleming type, at least 40 effective people, and a futility stop. It is given the
first 600 complete pairs in the order completed, with ability and difficulty offsets of zero.
A template that is not accepted by 600 pairs is rejected. The margin is a convention borrowed from differential item functioning (the ETS "negligible"
class, below about 0.43 logits). It is not derived from a learning outcome.

## Outcome and size

The outcome is the share of runs in which the gate accepts the template. Each of the five shifts gets
1,000 runs, so the Monte Carlo standard error is at most 1.6 points, and about 0.7 points at 5%.
Intervals are exact (Clopper-Pearson).

## Hypotheses (F2)

- **H1, false acceptance at the margin.** At -0.43 and at +0.43, the one-sided 95% upper bound on
  acceptance is below 7.5%. The nominal rate is 5%; 7.5% is Bradley's liberal robustness limit.
  With 1,000 runs this means at most 61 acceptances at each sign.
- **H2, false acceptance of large shifts.** At -0.64 and at +0.64, the one-sided 95% upper bound is
  below 5%: at most 38 acceptances at each sign.
- **H3, true acceptance.** With no shift, the one-sided 95% lower bound is above 80%: at least 822 acceptances. Earlier
  calculations with learners at 75 to 85% correct gave 64 to 81%, so this can fail.

Each hypothesis is judged alone, and all three are reported whatever they show. H1 and H2 need both
signs. The gate "works on the held-out family" only if H1, H2 and H3 all hold.

## Secondary results, with no pass or fail

- Pairs needed before a decision, at each shift.
- How far unchecked variants (accepted without the gate, at the item shift calibrated to +0.43 marginal) move the level Loti serves
  over the last quarter of a 240-trial run, compared with ordinary items and with unshifted variants.
- **Recovery check (F1 only):** bias, empirical and model standard error, and 95% coverage of the
  difficulty effects estimated by `calib/lltm.py` from data served by the staircase.
- **Progress figure (F1):** slopes of accuracy, served level and probe accuracy per 100 trials against
  the bands fixed in `sim/CONTRACT.md` (±0.02 accuracy, ±0.05 level).

## Rules

- The gate, the dispatcher, the study code, the learners and both families are frozen at the commit named when filing.
- One F2 run, repeated only if it crashes, with the same command and seed. Calibration and evaluation
  seeds are separate branches of the root seed 20270101; the served-level runs use the root seed itself:
  `python -m sim.gate_study --family f2 --reps 1000 --calibration-reps 40 --users 60 --seed 20270101 --out results/paper/gate-f2`
- H1 and H2 read `one_sided95_upper`, and H3 reads `one_sided95_lower`, in the run's `summary.csv`.
- Every planned run is counted. A run without a decision counts as not accepted.
- Any departure from this page is listed in the paper.

## Known limits

- Variants differ from ordinary items only by a constant shift. Variants that measure something else, or
  separate strong and weak learners differently, are not tested, and a difficulty test would miss some.
- Each learner gives about 30 answers in a gate run, so most are still far from their 85% level.
- One exercise type (matrix), one template at a time, and learners who never quit.
- Two response families, both written by the authors.

## Before filing

1. The study code is reviewed and merged, and its commit is written here: `______`.
2. The author reads and agrees with every line.
