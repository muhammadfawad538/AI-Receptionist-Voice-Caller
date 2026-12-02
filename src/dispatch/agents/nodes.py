"""Node implementations for M4's call graph. Each one does ONE step of a
call, mutates the shared `CallState`, persists it (docs/adr/0010), and
returns it.

Bound to a request's `session`/`gateway`/`embedder` via `CallNodes`
instances rather than routed through LangGraph's `config` mechanism —
keeps every node a plain `async def (state) -> CallState`, which is what
LangGraph expects, while keeping the actual dependencies explicit and
trivial to replace with fakes in a test.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.agents.persistence import persist_call_state
from dispatch.agents.schemas import (
    IntakeAssessment,
    NoMatchingPriceBookItemError,
    SelectedPriceBookItem,
)
from dispatch.agents.state import MAX_INTAKE_TURNS, CallStage, CallState
from dispatch.db.models import Job
from dispatch.guardrails.injection import wrap_untrusted
from dispatch.llm.gateway import Gateway
from dispatch.llm.prompts import PromptRegistry
from dispatch.llm.router import TaskType
from dispatch.llm.types import Message, Role
from dispatch.memory.customer_memory import load_property_memory
from dispatch.rag.answer import answer_with_citations
from dispatch.rag.embeddings import EmbeddingProvider
from dispatch.rag.rerank import rerank_candidates
from dispatch.rag.search import hybrid_search
from dispatch.tools.approval import get_approval_decision, request_approval
from dispatch.tools.availability import check_availability
from dispatch.tools.booking import book_technician
from dispatch.tools.quote import get_quote, list_price_book_items
from dispatch.tools.schemas import (
    BookingRequest,
    CheckAvailabilityRequest,
    QuoteRequest,
    QuoteResult,
    RequestApprovalRequest,
    SlotAlreadyBookedError,
)

_registry = PromptRegistry()


class GraphInvariantError(Exception):
    """Raised only for a state the graph's own sequencing guarantees can't
    happen (e.g. reaching `book` with no job_id) — a bug in the graph's
    wiring, not an expected runtime failure, so it's distinct from
    `ToolError`/`CitationValidationError` and friends, which ARE expected.
    """


def _format_price_book(items: list[QuoteResult]) -> str:
    return "\n".join(f"- {item.sku}: {item.description} (${item.unit_price})" for item in items)


class CallNodes:
    def __init__(
        self, session: AsyncSession, gateway: Gateway, embedder: EmbeddingProvider
    ) -> None:
        self._session = session
        self._gateway = gateway
        self._embedder = embedder

    async def greet(self, state: CallState) -> CallState:
        state.record_node_visit()
        # Emergencies skip intake entirely (docs/adr/0022, M9 Step B Q3) —
        # straight to diagnosis with whatever was just said, same
        # fast-track guarantee this already had before intake existed.
        state.stage = CallStage.DIAGNOSING if state.is_emergency else CallStage.INTAKE
        await persist_call_state(self._session, state)
        return state

    async def intake(self, state: CallState) -> CallState:
        """Multi-turn clarification before committing to diagnose/quote/
        book (docs/adr/0022). Runs once per turn the call spends in this
        stage — `state.customer_question` is THIS turn's raw utterance;
        `state.collected_summary` is the running understanding across
        however many intake turns it took.

        The turn cap (`MAX_INTAKE_TURNS`) is checked here, deterministically,
        REGARDLESS of what the LLM thinks — a caller who stays vague no
        matter how the question is rephrased still gets handed off, not
        interrogated forever (M9 Step B Q1).
        """
        state.record_node_visit()
        state.intake_turns += 1

        state.record_llm_call()
        prompt = _registry.get("classify_call_intent", version=2).render(
            earlier_summary=state.collected_summary or "(nothing yet)",
            latest_message=wrap_untrusted("Caller's message", state.customer_question or ""),
        )
        result = await self._gateway.generate_structured(
            task_type=TaskType.CLASSIFY_CALL_INTENT,
            messages=[Message(role=Role.USER, content=prompt)],
            response_model=IntakeAssessment,
        )

        state.collected_summary = result.data.summary
        state.intake_intent = result.data.intent
        has_enough = result.data.has_enough_info or state.intake_turns >= MAX_INTAKE_TURNS

        if not has_enough:
            state.pending_follow_up_question = result.data.follow_up_question
            # Set explicitly, not left implicit — every other node in
            # this file sets `state.stage` on every branch it takes, and
            # `_route_after_intake` depends on reading it here, not on
            # whatever the caller happened to set before invoking this
            # node. This invocation ends here (graph.py routes INTAKE
            # straight to END); the NEXT transcript resumes exactly here.
            state.stage = CallStage.INTAKE
            await persist_call_state(self._session, state)
            return state

        state.pending_follow_up_question = None
        state.customer_question = state.collected_summary

        if state.intake_intent == "discovery_call":
            # No diagnosis, no quote for a free discovery-call booking —
            # RAG grounded in the company's OWN documents would have
            # nothing relevant to say about a caller's novel project idea,
            # and there's nothing to price. Create the Job directly and
            # go straight to checking availability.
            job = Job(
                tenant_id=state.tenant_id,
                call_id=state.call_id,
                property_id=state.property_id,
                diagnosis_summary=state.collected_summary,
                status="draft",
            )
            self._session.add(job)
            await self._session.flush()
            state.job_id = job.id
            state.diagnosis_summary = state.collected_summary
            state.stage = CallStage.CHECKING_AVAILABILITY
        else:
            state.stage = CallStage.DIAGNOSING

        await persist_call_state(self._session, state)
        return state

    async def diagnose(self, state: CallState) -> CallState:
        state.record_node_visit()

        if not state.customer_question:
            state.stage = CallStage.FAILED
            state.failure_reason = "missing customer_question"
            await persist_call_state(self._session, state)
            return state

        state.record_llm_call()  # the embedding call: an external model call, same budget
        query_embedding = (await self._embedder.embed_batch([state.customer_question]))[0]

        candidates = await hybrid_search(
            self._session, state.tenant_id, state.customer_question, query_embedding, limit=5
        )
        if not candidates:
            state.stage = CallStage.FAILED
            state.failure_reason = "no relevant diagnostic information found"
            await persist_call_state(self._session, state)
            return state

        state.record_llm_call()
        reranked = await rerank_candidates(self._gateway, state.customer_question, candidates)

        # Looked up BEFORE the answer is generated, not after (M6's own
        # Step B lesson, docs/adr/0014) — so it can actually inform the
        # diagnosis, not just annotate one already reached. Skipped
        # entirely when there's no property (docs/adr/0022 — an IT-client
        # caller has no physical service address): calling it with
        # `property_id=None` would match every OTHER property-less job in
        # the tenant, not "nothing on file for this caller."
        customer_context = (
            await load_property_memory(self._session, state.tenant_id, state.property_id)
            if state.property_id is not None
            else None
        )

        state.record_llm_call()
        answer, _cited = await answer_with_citations(
            self._gateway, state.customer_question, reranked, customer_context=customer_context
        )

        job = Job(
            tenant_id=state.tenant_id,
            call_id=state.call_id,
            property_id=state.property_id,
            diagnosis_summary=answer.answer,
            status="draft",
        )
        self._session.add(job)
        await self._session.flush()

        state.job_id = job.id
        state.diagnosis_summary = answer.answer
        # A general question has nothing further to do — answered, no
        # quote, no booking (docs/adr/0022). Anything else (a support
        # ticket, or an emergency, which never sets intake_intent at all)
        # proceeds to quoting exactly as before.
        state.stage = (
            CallStage.ANSWERED if state.intake_intent == "general_inquiry" else CallStage.QUOTING
        )
        await persist_call_state(self._session, state)
        return state

    async def quote(self, state: CallState) -> CallState:
        state.record_node_visit()
        if state.job_id is None:
            raise GraphInvariantError("quote reached with no job_id — diagnose must run first")

        price_book = await list_price_book_items(self._session, state.tenant_id)
        if not price_book:
            state.stage = CallStage.FAILED
            state.failure_reason = "no price book configured for this tenant"
            await persist_call_state(self._session, state)
            return state

        state.record_llm_call()
        prompt = _registry.get("select_price_book_item", version=4).render(
            diagnosis=wrap_untrusted("Diagnosed issue", state.diagnosis_summary or ""),
            price_book=_format_price_book(list(price_book)),
        )
        result = await self._gateway.generate_structured(
            task_type=TaskType.SELECT_PRICE_BOOK_ITEM,
            messages=[Message(role=Role.USER, content=prompt)],
            response_model=SelectedPriceBookItem,
        )

        selected = next((item for item in price_book if item.sku == result.data.sku), None)
        if selected is None:
            raise NoMatchingPriceBookItemError(result.data.sku)

        quoted = await get_quote(
            self._session, QuoteRequest(tenant_id=state.tenant_id, sku=selected.sku)
        )

        await self._session.execute(
            update(Job)
            .where(Job.id == state.job_id)
            .values(quoted_amount=quoted.unit_price, status="quoted")
        )
        await self._session.flush()

        state.quoted_sku = quoted.sku
        state.quoted_amount = quoted.unit_price
        state.stage = CallStage.CHECKING_AVAILABILITY
        await persist_call_state(self._session, state)
        return state

    async def check_availability_node(self, state: CallState) -> CallState:
        state.record_node_visit()

        result = await check_availability(
            self._session,
            CheckAvailabilityRequest(tenant_id=state.tenant_id, earliest=datetime.now(UTC)),
        )
        if not result.slots:
            state.stage = CallStage.FAILED
            state.failure_reason = "no technician availability found"
            await persist_call_state(self._session, state)
            return state

        first_slot = result.slots[0]
        state.selected_slot_id = first_slot.slot_id
        state.selected_technician_id = first_slot.technician_id
        state.selected_technician_name = first_slot.technician_name
        state.selected_slot_starts_at = first_slot.starts_at
        state.stage = CallStage.AWAITING_APPROVAL if state.is_emergency else CallStage.BOOKING
        await persist_call_state(self._session, state)
        return state

    async def await_approval(self, state: CallState) -> CallState:
        state.record_node_visit()
        if state.job_id is None:
            raise GraphInvariantError(
                "await_approval reached with no job_id — diagnose must run first"
            )

        if state.pending_approval_id is None:
            state.record_side_effecting_call()
            result = await request_approval(
                self._session,
                RequestApprovalRequest(
                    tenant_id=state.tenant_id,
                    job_id=state.job_id,
                    kind="emergency_dispatch",
                    payload={"reason": "caller-flagged emergency"},
                ),
            )
            state.pending_approval_id = result.approval_id
            await persist_call_state(self._session, state)
            return state

        decision = await get_approval_decision(
            self._session, state.tenant_id, state.pending_approval_id
        )
        if decision.status == "approved":
            state.stage = CallStage.BOOKING
        elif decision.status == "rejected":
            state.stage = CallStage.FAILED
            state.failure_reason = "emergency dispatch was not approved"
        # else: still pending — stage stays AWAITING_APPROVAL, this
        # invocation ends here and a later one resumes it (see graph.py's
        # start router).
        await persist_call_state(self._session, state)
        return state

    async def book(self, state: CallState) -> CallState:
        state.record_node_visit()
        if (
            state.job_id is None
            or state.selected_slot_id is None
            or state.selected_technician_id is None
        ):
            raise GraphInvariantError(
                "book reached without a job_id/selected_slot_id/selected_technician_id — "
                "check_availability must run first"
            )

        state.record_side_effecting_call()
        try:
            booking = await book_technician(
                self._session,
                BookingRequest(
                    tenant_id=state.tenant_id,
                    job_id=state.job_id,
                    technician_id=state.selected_technician_id,
                    slot_id=state.selected_slot_id,
                    # Deterministic, not random: a retry of THIS call's
                    # booking attempt must land on the exact same
                    # idempotency_key as any prior attempt, which a fresh
                    # uuid4() per call could never guarantee.
                    idempotency_key=f"{state.call_id}:book",
                ),
            )
        except SlotAlreadyBookedError:
            state.stage = CallStage.FAILED
            state.failure_reason = "selected slot was taken before booking completed"
            await persist_call_state(self._session, state)
            return state

        state.booking_id = booking.booking_id
        state.stage = CallStage.CONFIRMED
        await self._session.execute(
            update(Job).where(Job.id == state.job_id).values(status="booked")
        )
        await self._session.flush()
        await persist_call_state(self._session, state)
        return state
