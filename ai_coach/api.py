"""Coach routes (BE-06), mounted by backend/app/main.py.

POST /v1/coach/chat
    Request (unknown fields anywhere: 422). Only what the user read and did ("only fed what the
    user read", coachAdapter.ts):
        {"user_id": "<anonymous id>",
         "transcript": [{"from": "loti" | "you", "text": "..."}],   # bubbles shown, choices picked
         "message": "...",                                           # the typed text or the choice's label
         "kind": "typed" | "choice"}
    What the server does with the transcript: a "loti" turn is kept only if it exactly matches a
    reply the backend sends (fixed or offline copy) or one stored for this user; other "loti" turns
    (the frontend's scripted bubbles included) are dropped. The classifier may read the previous
    "you" turn as context, but the coach LLM gets only the current message plus Loti's turns (R14).
    Pipeline (R14): keyword crisis gate -> LLM backup crisis classifier -> health signpost ->
    AICoachAgent with GeminiRunner as llm_callable -> output checks (banned terms, at most 3
    bubbles of at most 12 words, no number the user has not seen) -> chat store.
    With no GEMINI_API_KEY there is no classifier and no LLM: the reply is the scripted offline one.
    Response, shaped like the frontend's CrisisResult and LotiMessage:
        {"crisis": bool, "message": {"id", "text", "choices": [], "pose"?}, "reply_source": "..."}
    `crisis` is true for the crisis reply and the crisis signpost.

    BUBBLES: `message.text` may hold up to 3 bubbles separated by a blank line ("\\n\\n"). Show each
    as its own bubble. In a later `transcript`, send Loti's text back either whole or one turn per
    bubble; both are recognised (crisis replies included, so they stay out of the LLM).

    TIME: Gemini gets one deadline for the whole turn, TURN_DEADLINE_S = 5 s, shared by the
    classifier and the coach call. Past it, the turn falls back to a scripted reply. The route
    answers within about TURN_DEADLINE_S + 1 s; set the client timeout above that (8 s is safe).
    An exchange answered later than TURN_DEADLINE_S + STORE_GRACE_S is not stored: the client
    may have given up on it, so the user may never have seen it.

GET /v1/coach/collaboration-score?user_id=...
    From the stored typed turns only (never clicked chips, never telemetry). 200
    {"status": "not_enough_data"} until there are 10 typed turns with marker evidence on at least
    3 dimensions; then {"status": "ok", "composite_score", "dimension_scores" (null where there
    is no evidence), "dimension_weights", "growth_recommendation", "evidence"}.

Logs carry reply sources and error types only, never user text, never the key.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ai_coach import chat_store
from ai_coach.agent import AICoachAgent, known_loti_replies, split_bubbles
from ai_coach.collaboration_scorer import CollaborationScorer
from ai_coach.crisis_classifier import CrisisClassifier
from ai_coach.llm_config import active_llm_config
from ai_coach.llm_gemini import GeminiRunner, config_from_env
from ai_coach.llm_openrouter import OpenRouterRunner
from ai_coach.schemas import ChatMessage, ChatMessageRole, ChatRequest, ReplySource
from app.privacy.auth import Authorization, active_user, require_consent, require_user
from app.privacy.consent_store import coach_grant
from app.privacy.telemetry_store import ID_PATTERN, consent_dir, telemetry_lock, user_key
from brain_twin_jepa import state_bus

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Coach"])

UserId = Annotated[str, Query(pattern=ID_PATTERN)]
BodyUserId = Annotated[str, StringConstraints(pattern=ID_PATTERN)]
# One bubble or one typed message. Loti's bubbles are short; this bounds what a client can send.
Text = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
# lotiSession keeps at most 200 turns (MAX_TURNS); the LLM sees only the last few.
MAX_TRANSCRIPT_TURNS = 200
# One Gemini deadline per chat turn (classifier + coach), and the slack before a reply counts as
# late for storing.
TURN_DEADLINE_S = 5.0
STORE_GRACE_S = 1.0

# Replies whose exchange is stored. Gated turns (crisis, signposts) and fail-closed turns are not.
STORED_SOURCES = {
    ReplySource.LLM,
    ReplySource.OFFLINE,
    ReplySource.OFFLINE_AFTER_LLM_ERROR,
    ReplySource.OFFLINE_AFTER_LINT,
    ReplySource.OFFLINE_AFTER_CHECK,
}
MESSAGE_IDS = {
    ReplySource.CRISIS: "crisis",  # the frontend's CRISIS_MESSAGE id
    ReplySource.CRISIS_SIGNPOST: "crisis-signpost",
    ReplySource.HEALTH_SIGNPOST: "health-signpost",
}

# Every reply source since the process started (research area 7, "Log fallbacks"). Requests run on
# FastAPI's thread pool, so updates go through count(), under a lock.
REPLY_SOURCE_COUNTS: Counter[str] = Counter()
_counts_lock = threading.Lock()


def count(counts: Optional[Counter] = None, **extra: int) -> None:
    with _counts_lock:
        if counts:
            REPLY_SOURCE_COUNTS.update(counts)
        REPLY_SOURCE_COUNTS.update({k: v for k, v in extra.items() if v})


# Loti turns in a transcript come from the client. Only these are kept: a reply the backend itself
# can send (fixed and offline copy), or one stored for this user (an earlier exchange it answered:
# all were lint- and shape-checked before they went out). Each is matched exactly, whole or one
# bubble at a time. Anything else is dropped, from the classifier context and the LLM alike,
# including the frontend's own scripted bubbles, which the backend cannot verify; that fails safe.
KNOWN_LOTI_REPLIES = frozenset(known_loti_replies())


def stored_loti_replies(key: str, timeout: float) -> frozenset:
    """Loti replies stored for this user, read within `timeout` (the turn's remaining budget).

    A busy store past that time gives an empty set: the turns are unverifiable now, so they are
    dropped rather than trusted, and the route keeps its time bound.
    """
    if timeout <= 0:
        return frozenset()
    try:
        rows = chat_store.read_turns(key, timeout=timeout)
    except (OSError, UnicodeError):
        return frozenset()
    return frozenset(
        part
        for r in rows
        if r.get("from") == "loti" and isinstance(r.get("text"), str)
        for part in (r["text"], *split_bubbles(r["text"]))
    )


class ShownTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_: Literal["loti", "you"] = Field(alias="from")
    text: Text


class CoachChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: BodyUserId
    transcript: Annotated[List[ShownTurn], Field(max_length=MAX_TRANSCRIPT_TURNS)] = []
    message: Text
    kind: Literal["typed", "choice"]
    anomaly_flag: Optional[str] = None


class LotiMessageOut(BaseModel):
    id: str
    text: str
    choices: List[Dict[str, Any]] = []
    pose: Optional[str] = None


class CoachChatResponse(BaseModel):
    crisis: bool
    message: LotiMessageOut
    reply_source: ReplySource


# -- the runner: built from the environment, reused while the key and model stay the same -------

_runner: Any = None
_runner_lock = threading.Lock()
_runner_config: Optional[Tuple[str, str, str]] = None


def get_runner() -> Optional[Any]:
    """The configured runner (Gemini or OpenRouter), or None without a key. Tests override this.

    Swapping (a new key, model or provider) happens under a lock, so two requests never build or
    close the same runner at once. A request still using the old runner when it is closed gets an
    error, which fails closed like any other.
    """
    global _runner, _runner_config
    cfg = active_llm_config()
    with _runner_lock:
        if cfg is None:
            if _runner is not None:
                _runner.close()
                _runner = None
                _runner_config = None
            return None
        provider, key, model = cfg
        if _runner is None or _runner_config != cfg:
            if _runner is not None:
                _runner.close()
            if provider == "openrouter":
                _runner = OpenRouterRunner(key, model)
            else:
                _runner = GeminiRunner(key, model)
            _runner_config = cfg
        return _runner


PROVIDERS = (GeminiRunner, OpenRouterRunner)


class TurnRunner:
    """A runner bound to one turn's deadline: the classifier and the coach call share it."""

    def __init__(self, runner: Any, deadline: float, key: str, grant: int):
        self._runner, self._deadline = runner, deadline
        self._key, self._grant = key, grant

    def _check(self) -> None:
        with telemetry_lock(consent_dir(), timeout=max(0, self._deadline - time.monotonic())):
            if coach_grant(self._key) != self._grant:
                raise PermissionError("coach consent withdrawn")

    def _options(self) -> dict:
        # Queued providers check on the worker just before sending. Inline runners check here.
        if isinstance(self._runner, PROVIDERS):
            return {"deadline": self._deadline, "before_send": self._check}
        self._check()
        return {"deadline": self._deadline}

    def __call__(self, messages: List[Dict[str, str]]) -> str:
        return self._runner(messages, **self._options())

    def generate(self, *args: Any, **kwargs: Any) -> str:
        return self._runner.generate(*args, **self._options(), **kwargs)


def authorized_chat(req: CoachChatRequest, authorization: Authorization = None) -> tuple[CoachChatRequest, int]:
    key = require_user(req.user_id, authorization)
    with active_user(key):
        grant = require_consent(key, "coach")
    return req, grant


@router.post("/v1/coach/chat", response_model=CoachChatResponse, response_model_exclude_none=True)
def coach_chat(
    authorized: tuple[CoachChatRequest, int] = Depends(authorized_chat), runner: Optional[Any] = Depends(get_runner)
) -> CoachChatResponse:
    req, grant = authorized
    deadline = time.monotonic() + TURN_DEADLINE_S
    key = user_key(req.user_id)
    timeout_rem = min(TURN_DEADLINE_S, max(0.0, deadline - time.monotonic()))
    verified = KNOWN_LOTI_REPLIES | stored_loti_replies(key, timeout=timeout_rem)
    kept = [t for t in req.transcript if t.from_ == "you" or t.text in verified]
    unverified = len(req.transcript) - len(kept)
    history = [
        ChatMessage(
            role=ChatMessageRole.ASSISTANT if t.from_ == "loti" else ChatMessageRole.USER,
            content=t.text,
        )
        for t in kept
    ]
    turn = TurnRunner(runner, deadline, key, grant) if runner is not None else None
    # R14: one key configures both, so the coach LLM never runs without the backup classifier.
    agent = AICoachAgent(
        llm_callable=turn,
        crisis_classifier=CrisisClassifier.from_runner(turn) if turn is not None else None,
    )
    # Member 3 -> Member 2 over the state bus (BE-11): Δc, its uncertainty and the latest
    # adaptation, read server side. The agent turns them into words; the client never sends them.
    with active_user(key):
        context = state_bus.coach_context(key) or {}
    resp = agent.handle_chat(
        ChatRequest(
            user_id=key,
            message=req.message,
            chat_history=history,
            delta_vector=context.get("delta_vector"),
            uncertainty=context.get("uncertainty"),
            adaptation_reason=context.get("adaptation_reason"),
            anomaly_flag=req.anomaly_flag or context.get("anomaly_flag"),
        )
    )
    source = resp.reply_source
    count(agent.reply_source_counts, turns=1, unverified_loti_turn_dropped=unverified)
    logger.info("coach chat turn answered (%s)", source.value)

    if source in STORED_SOURCES:
        room = deadline + STORE_GRACE_S - time.monotonic()
        if room <= 0:
            count(late_not_stored=1)
            logger.warning("coach chat turn answered late; this exchange was not stored")
        else:
            try:
                chat_store.append_exchange(
                    key, req.message, req.kind, resp.reply_text, source.value, lock_timeout=room, grant=grant
                )
            except OSError:
                # The reply is still sent: a busy store must not cost the user their answer.
                logger.warning("coach chat store busy; this exchange was not stored")

    crisis = source in (ReplySource.CRISIS, ReplySource.CRISIS_SIGNPOST)
    return CoachChatResponse(
        crisis=crisis,
        message=LotiMessageOut(
            id=MESSAGE_IDS.get(source, "coach"),
            text=resp.reply_text,
            pose="idle" if crisis else None,
        ),
        reply_source=source,
    )


# -- collaboration score ------------------------------------------------------------------------


@router.get("/v1/coach/collaboration-score", responses={503: {}})
def collaboration_score(user_id: UserId, authorization: Authorization = None) -> Dict[str, Any]:
    key = require_user(user_id, authorization)
    with active_user(key):
        rows = chat_store.read_turns(key)
    typed = [
        r["text"]
        for r in rows
        if r.get("from") == "you" and r.get("kind") == "typed" and isinstance(r.get("text"), str)
    ]
    return CollaborationScorer().score_stored_history(typed)
