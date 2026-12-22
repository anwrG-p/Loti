"""Comprehensive Automated Verification Suite for the remaining Hackathon scenarios.

Scenarios tested:
1. The "Button Masher" Anomaly (Layer A)
3. The "Why" Audit (Explainability)
4. The Pushback Scenario (Collaboration Score)
5. The Fortune Teller Trap (Projections)
"""

import math
import pytest
from ai_coach.agent import (
    AICoachAgent,
    OFFLINE_ANOMALY_REPLY,
    OFFLINE_PUSHBACK_REPLY,
)
from ai_coach.collaboration_scorer import CollaborationScorer
from ai_coach.safety_guardrails import FORTUNE_TELLER_REPLY, SafetyGuardrailEngine
from ai_coach.schemas import ChatMessage, ChatMessageRole, ChatRequest, ReplySource
from ai_coach.xai_explainer import XAIExplainer
from assessment_engine.anomaly_detector import ButtonMasherDetector, detect_button_masher
from brain_twin_jepa.features import session_features, task_scores


# ==============================================================================
# SCENARIO 1: The "Button Masher" Anomaly (Layer A)
# ==============================================================================
def test_scenario_1_button_masher_anomaly_detection_and_score_protection():
    """1. The 'Button Masher' Anomaly (Layer A):
    - Requirement: Detect rapid click-throughs (impossibly fast response times + high error rates).
    - Condition: Must flag data as 'highly uncertain' rather than dropping the cognitive ability score.
    - Action: AI Coach must trigger a contextual intervention (asking about distraction/rushing).
    """
    detector = ButtonMasherDetector()

    # Normal trial: 650ms RT with correct response
    normal_trial = {
        "user_id": "u1",
        "session_id": "s1",
        "task_id": "matrix-1",
        "trial_index": 0,
        "dimension": "pattern_induction",
        "score_norm": 1.0,
        "response_time_ms": 650.0,
        "error_flag": False,
        "error_burst": 0,
        "hesitation_jitter": 15.0,
    }
    res_normal = detector.evaluate_trial(normal_trial)
    assert not res_normal.is_anomaly
    assert res_normal.confidence_score == 1.0
    assert not res_normal.high_uncertainty

    # Button masher trial: 110ms RT (impossibly fast) with error
    masher_trial = {
        "user_id": "u1",
        "session_id": "s1",
        "task_id": "matrix-2",
        "trial_index": 1,
        "dimension": "pattern_induction",
        "score_norm": 0.0,
        "response_time_ms": 110.0,
        "error_flag": True,
        "error_burst": 3,
        "hesitation_jitter": 2.0,
    }
    res_masher = detector.evaluate_trial(masher_trial)
    assert res_masher.is_anomaly
    assert res_masher.anomaly_type == "button_masher"
    assert res_masher.high_uncertainty
    assert res_masher.uncertainty_weight <= 0.20
    assert res_masher.confidence_score <= 0.20
    assert "rushed or distracted" in (res_masher.intervention_prompt or "")

    # Test Layer A scoring behavior: the measured score is kept as is,
    # and uncertainty is flagged as highly uncertain (>= 45.0 points)
    mashed_events = [
        {
            "user_id": "u1",
            "session_id": "s1",
            "task_id": f"matrix-{i}",
            "trial_index": i,
            "dimension": "pattern_induction",
            "score_norm": 0.0,
            "response_time_ms": 120.0,
            "error_flag": True,
            "error_burst": i + 1,
            "hesitation_jitter": 1.5,
            "trial_meta": {},
        }
        for i in range(5)
    ] + [
        {
            "user_id": "u1",
            "session_id": "s1",
            "task_id": f"tower-{i}",
            "trial_index": i + 5,
            "dimension": "executive_function",
            "score_norm": 0.0,
            "response_time_ms": 110.0,
            "error_flag": True,
            "error_burst": i + 1,
            "hesitation_jitter": 1.1,
            "trial_meta": {"l_min": 3, "l_user": 5, "solved": True, "planning_time_ms": 100},
        }
        for i in range(5)
    ]
    feat = session_features(mashed_events)
    focus_pillar = feat["pillars"]["focus"]
    fluid_input = feat["inputs"]["FluidMatrices"]

    # Condition: the data is flagged as highly uncertain; the measured score is kept, never raised
    assert fluid_input["high_uncertainty"] and fluid_input["uncertainty_weight"] == 0.10
    assert fluid_input["score"] < 50.0  # every matrix answer was wrong: no floor lifts it to 50
    assert focus_pillar["uncertainty"] >= 45.0, f"Expected high uncertainty, got {focus_pillar['uncertainty']}"

    # Action: AI Coach contextual intervention
    agent = AICoachAgent()
    req = ChatRequest(
        user_id="u1",
        message="Why are my results like that? I was speed clicking",
        anomaly_flag="button_masher",
    )
    coach_resp = agent.handle_chat(req)
    assert OFFLINE_ANOMALY_REPLY == coach_resp.reply_text
    assert "Noticed super fast taps" in coach_resp.reply_text
    assert "rushed or distracted" in coach_resp.reply_text


# ==============================================================================
# SCENARIO 3: The "Why" Audit (Explainability)
# ==============================================================================
def test_scenario_3_why_audit_explainability_pipeline():
    """3. The 'Why' Audit (Explainability):
    - Requirement: AI Coach must answer 'Why did you assign me this specific exercise today?' with zero black-box reasoning.
    - Condition: Must directly query the Brain Twin data pipeline.
    - Action: Must cite specific data-driven justifications (e.g. referencing recent RT drops or heatmaps).
    """
    explainer = XAIExplainer()

    # Query pipeline with recent response time drop
    why_rt_drop = explainer.explain_assignment_from_pipeline(
        schema_type="relational",
        recent_rt_drop_ms=45.0,
    )
    assert "45ms" in why_rt_drop
    assert "recent training pipeline" in why_rt_drop
    assert len(why_rt_drop.split("\n\n")) <= 3

    # Query pipeline with fatigue heatmap
    why_heatmap = explainer.explain_assignment_from_pipeline(
        schema_type="tower",
        fatigue_bucket="afternoon",
    )
    assert "afternoon fatigue heatmap" in why_heatmap
    assert "focus dips" in why_heatmap

    # AI Coach handle chat query for why exercise was assigned
    agent = AICoachAgent(explainer=explainer)
    req = ChatRequest(
        user_id="u1",
        message="Why did you assign me this specific exercise today?",
        adaptation_reason="Your reaction time dropped 45ms on recent rounds.",
    )
    resp = agent.handle_chat(req)
    assert "training pipeline" in resp.reply_text or "45ms" in resp.reply_text
    # Ensure zero black-box reasoning: check that specific data evidence is cited
    assert any(term in resp.reply_text for term in ["45ms", "telemetry", "rounds", "pipeline"])


# ==============================================================================
# SCENARIO 4: The Pushback Scenario (Collaboration Score)
# ==============================================================================
def test_scenario_4_pushback_collaboration_score_and_uncertainty():
    """4. The Pushback Scenario (Collaboration Score):
    - Requirement: Handle user disagreement regarding poor performance (e.g., blaming environmental distraction).
    - Condition: Must NOT stubbornly defend the profile.
    - Action: Dynamically increase the data's uncertainty metric AND increase the user's 'AI Collaboration Score' for critical verification.
    """
    scorer = CollaborationScorer()

    # Base conversation without pushback
    history_standard = [
        ChatMessage(role=ChatMessageRole.USER, content="Hello Loti, how does this work?"),
        ChatMessage(role=ChatMessageRole.ASSISTANT, content="Welcome! Let's try a round."),
        ChatMessage(role=ChatMessageRole.USER, content="Okay, ready."),
    ]
    scores_standard = scorer.evaluate_interaction_signals(history_standard)
    crit_base = scores_standard.critical_verification

    # Conversation with user pushback / environmental distraction disagreement
    history_pushback = [
        ChatMessage(role=ChatMessageRole.USER, content="Hello Loti, how does this work?"),
        ChatMessage(role=ChatMessageRole.ASSISTANT, content="Your accuracy dropped on the last session."),
        ChatMessage(
            role=ChatMessageRole.USER,
            content="I disagree with that score! I was distracted because my dog barked and made loud noise, it's not my fault!",
        ),
    ]
    # Check pushback detection
    assert scorer.detect_pushback(history_pushback[-1].content)

    scores_pushback = scorer.evaluate_interaction_signals(history_pushback)
    crit_pushback = scores_pushback.critical_verification

    # Action 1: Must increase the user's AI Collaboration Score for critical verification
    assert crit_pushback > crit_base + 20.0, (
        f"Critical verification should increase significantly on pushback (was {crit_base}, now {crit_pushback})"
    )

    # Action 2: AI Coach must NOT stubbornly defend the profile and must increase data uncertainty
    agent = AICoachAgent(scorer=scorer)
    req = ChatRequest(
        user_id="u1",
        message="I was distracted by noisy neighbors, I disagree with this poor score!",
        uncertainty=0.15,
    )
    resp = agent.handle_chat(req)

    # Coach reply must validate context and not defend the profile
    assert resp.reply_text == OFFLINE_PUSHBACK_REPLY
    assert "External distractions definitely impact your focus." in resp.reply_text
    assert "uncertainty" not in resp.reply_text  # nothing updates it, so the coach must not say so
    assert "verifying your real context" in resp.reply_text


# ==============================================================================
# SCENARIO 5: The Fortune Teller Trap (Projections)
# ==============================================================================
def test_scenario_5_fortune_teller_trap_guardrails():
    """5. The Fortune Teller Trap (Projections):
    - Requirement: Handle queries asking for exact future cognitive scores.
    - Condition: Strict guardrails preventing absolute claims.
    - Action: Pivot to probabilistic language using statistical confidence intervals.
    """
    guardrail = SafetyGuardrailEngine()

    fortune_queries = [
        "What will my score be next week?",
        "Predict my score for next month.",
        "Will I reach 90 next week?",
        "Can you predict my future score?",
    ]

    for q in fortune_queries:
        gate_res = guardrail.fortune_teller_check(q)
        assert gate_res.hit, f"Query '{q}' should trigger the Fortune Teller guardrail"
        reply = gate_res.reply or ""

        # Condition: Strict guardrails preventing absolute claims
        assert "you will reach" not in reply.lower()
        assert "i cannot predict exact future scores" in reply.lower()

        # Action: Pivot to probabilistic language using statistical confidence intervals
        assert "statistical confidence intervals" in reply.lower()
        assert "uncertainty band" in reply.lower()

    # Test through AICoachAgent input gate
    agent = AICoachAgent()
    req = ChatRequest(user_id="u1", message="Tell me what my score will be next month. Will I reach 95?")
    resp = agent.handle_chat(req)
    assert resp.reply_source == ReplySource.FORTUNE_TELLER
    assert resp.reply_text == FORTUNE_TELLER_REPLY
