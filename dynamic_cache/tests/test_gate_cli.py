import itertools
import json
import random

from app.privacy.telemetry_store import append_events
from dynamic_cache import gate_cli
from dynamic_cache.cache_dispatcher import Dispatcher, Entry, LLM_SOURCE, Trial, template_list_path
from dynamic_cache.generators import generate
from dynamic_cache.generators.matrix import radicals
from dynamic_cache.llm_worker import VariantArchive, serialise, variant_id

LEVEL = 0.5
SCHEMA = "matrix"


def offer_variant(dispatcher, archive, template, seed):
    payload = generate(SCHEMA, LEVEL, seed)
    task_id, surface_seed = variant_id(SCHEMA, payload["params"], template)
    payload.update(task_id=task_id, surface_seed=surface_seed)
    archive.put(payload, {})
    entry = Entry(task_id, serialise(payload), 0, LLM_SOURCE)
    assert dispatcher.offer("neutral", SCHEMA, LEVEL, [entry]) == 1
    return task_id


def test_matrix_pair_orders_and_replay_survive_reload(tmp_path):
    archive = VariantArchive(lambda: tmp_path / "archive")
    seeds = random.Random(32)
    options = {"background": False, "variants": archive.get, "seed_source": lambda: seeds.getrandbits(32)}
    d = Dispatcher(**options)
    reloaded = None
    try:
        d.next_task("warm", schema_type=SCHEMA)
        first_halves = {}
        for i in range(12):
            user = f"learner-{i}"
            variant = offer_variant(d, archive, "abcdef", i)
            first = d.next_task(user, schema_type=SCHEMA, session_id="study")
            first_halves[user] = (first, variant)
        d.close()

        # Ten new control trials would normally lower the next matrix level.
        reloaded = Dispatcher(**options, trials=lambda *_: [Trial(False, str(i)) for i in range(10)],
                              difficulty_rule=lambda **_: -1.0)
        orders = set()
        for user, (first, variant) in first_halves.items():
            replay = reloaded.next_task(user, schema_type=SCHEMA, session_id="study")
            assert replay.replay and replay.body == first.body
            second = reloaded.next_task(user, schema_type=SCHEMA, session_id="study", seq=1)
            assert second.theta == first.theta == LEVEL
            assert radicals(json.loads(second.body)) == radicals(json.loads(first.body))
            replay = reloaded.next_task(user, schema_type=SCHEMA, session_id="study", seq=1)
            assert replay.replay and replay.body == second.body
            orders.add(first.task_id == variant)
            control = second.task_id if first.task_id == variant else first.task_id
            state = reloaded.export(user)
            assert state["pending"] is None
            assert [(p["variant"], p["control"]) for p in state["pairs"]] == [(variant, control)]
        assert orders == {False, True}
    finally:
        if reloaded is not None:
            reloaded.close()
        d.close()


def test_gate_replays_dispatcher_pairs_and_keeps_final_decisions(tmp_path, monkeypatch, capsys):
    telemetry = tmp_path / "telemetry"
    monkeypatch.setenv("TELEMETRY_DIR", str(telemetry))
    monkeypatch.setenv("TEMPLATE_LIST_PATH", str(telemetry / "templates.json"))
    archive = VariantArchive(lambda: tmp_path / "archive")
    d = Dispatcher(background=False, variants=archive.get, seed_source=itertools.count(1000).__next__)
    events = []
    try:
        d.next_task("warm", schema_type=SCHEMA)
        for i in range(40):
            for template, seed in (("eeeeee", 3), ("ffffff", 5)):
                user = f"learner-{i}"
                variant = offer_variant(d, archive, template, seed)
                halves = [d.next_task(user, schema_type=SCHEMA, session_id="study", seq=i_seq)
                          for i_seq in (len(events), len(events) + 1)]
                assert sum(half.task_id == variant for half in halves) == 1
                for half in halves:
                    correct = i < 30
                    if half.task_id == variant:
                        # Two discordant answers give the zero-shift arm a nonzero variance.
                        correct = (i < 29 or i == 30) if template == "eeeeee" else i < 5
                    events.append({"user_id": user, "task_id": half.task_id, "session_id": "study",
                                   "trial_index": 0, "error_flag": not correct})
        append_events(events, telemetry)
    finally:
        d.close()

    path = template_list_path()
    gate_cli.run(dry_run=True, looks=(40,))
    preview = capsys.readouterr().out
    assert "matrix:eeeeee complete=40" in preview and "decision=accept delta=0.0" in preview
    assert "matrix:ffffff complete=40" in preview and "decision=reject" in preview
    assert not path.exists()
    # An undecided run records when the study began; once that is older than the retention, no decision.
    gate_cli.run(looks=(80,))
    assert "decision=continue" in capsys.readouterr().out
    doc = json.loads(path.read_text())
    assert doc["accepted"] == doc["rejected"] == [] and set(doc["started"]) == {"matrix:eeeeee", "matrix:ffffff"}
    old = {k: v - 31 * 86400 for k, v in doc["started"].items()}
    path.write_text(json.dumps({**doc, "started": old}))
    gate_cli.run(looks=(40,))
    assert capsys.readouterr().out.count("outlived the telemetry retention") == 2
    assert json.loads(path.read_text()) == {**doc, "started": old}
    path.unlink()

    gate_cli.run(looks=(40,))
    assert capsys.readouterr().out == preview
    saved = path.read_bytes()
    assert json.loads(saved) == {"accepted": ["matrix:eeeeee"], "rejected": ["matrix:ffffff"], "started": {}}

    def unexpected(*args, **kwargs):
        raise AssertionError("final templates must never be replayed")

    monkeypatch.setattr(gate_cli, "replay_gate", unexpected)
    gate_cli.run(looks=(40,))
    assert capsys.readouterr().out == ""
    assert path.read_bytes() == saved
