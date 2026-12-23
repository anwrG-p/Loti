# Plan: can a real LLM write usable matrix variants?

Written before the run. This study is **exploratory**: it has no pass marks, it is not part of the
registered F2 study (`sim/PREREGISTRATION.md`), and it changes nothing in the gate, dispatcher or simulator.
No person takes part, so it says nothing about how hard the puzzles are for people.

## Generation

- **Model:** `claude-sonnet-5-6` at medium effort, called through Claude Code in headless mode (`claude -p`),
  with tools, plugins, MCP servers and personal settings off. The live app uses Gemini, so the results
  describe this model only.
- **Prompt:** the one Loti's pool worker builds (`dynamic_cache/llm_worker.py`), unchanged. Loti gives Gemini
  the response schema as a decoding constraint. Headless mode has no equal, so the schema is appended to the
  system prompt as text. Temperature cannot be set.
- **Size:** 50 calls of 6 puzzles, 10 calls at each of the levels 0, 0.3, 0.5, 0.8 and 1.0. These levels
  ask for five different combinations of the three difficulty features.
- A call that fails (network, limits) is repeated. A reply is never repeated or edited. If a reply cannot be
  read, all 6 of its puzzles count as failed, and so does any puzzle missing from a reply.
- One trial call per setup checks that the plumbing works. It is not part of the results.

## Measures

1. **Yield:** the share of the 300 requested puzzles that pass all of Loti's checks and are new (not an exact
   repeat of an earlier one or of the example in the prompt), in total and per level. For the others, the
   first check that failed.
2. **Feature match:** among puzzles with one correct answer, the share with exactly the requested features.
3. **Variety:** among the accepted puzzles at each level, the number of different rule patterns (which rule
   each of shape, count and colour follows) and their entropy in bits. The comparison is the mean over 200
   sets, of the same size, of rule-generated puzzles with the same features. Also the position of the answer.

Intervals are 95% bootstrap intervals over calls within level, because puzzles from one reply are not
independent. All raw replies are kept in `docs/paper/data/`, since the run cannot be reproduced exactly.

## Added after seeing the results

- **Repeated grids:** measure 1 only counts exact copies. We added the number of puzzles at each level whose
  solved 3x3 grid had already appeared at that level, even with other answer options, against the mean for
  equally many rule-generated puzzles with the same features.
- **Separate checker:** every puzzle was also checked once with a separately written rule checker. It agreed
  with Loti's solver on all 300.
- **Option colours:** the number of accepted puzzles whose answer options differ in colour, against the share
  in 3,000 rule-generated puzzles per level. Found during review.
- **Answer position by place in the reply:** also found during review. In 29 of the 30 six-option calls the
  first puzzle's answer was the third option.

**Departure:** the plan promised a bootstrap interval for the yield. We dropped it, because an exact copy is
judged against earlier calls, so calls are not independent for that measure.
