"""Bind extraction, execution and human decisions without storing document text in the ledger."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .archive import dump_record, load_record
from .contracts import Block, ExtractedEvidence
from .errors import AnchoraError, boundary
from .evidence import verify
from .extraction import Policy, Result, Source, extract
from .runtime import Ledger, Run, fingerprint


@dataclass(frozen=True, slots=True, repr=False)
class Plan:
    source: Source
    policy: Policy
    blocks: tuple[Block, ...]
    adapter_revision: str

    @boundary("plan")
    def digest(self, scope: str) -> str:
        """Use exact archived inputs, including selected block order and adapter configuration ID."""
        s = self.source
        if scope != s.snapshot.scope_id or scope != s.version.scope_id:
            raise AnchoraError("SCOPE_MISMATCH", "plan")
        if not self.blocks or not self.adapter_revision.strip():
            raise AnchoraError("EMPTY_PLAN", "plan")
        selection = json.dumps([b.block_id for b in self.blocks]).encode()
        return fingerprint(
            b"anchora.plan.1",
            dump_record(s.version),
            dump_record(s.snapshot),
            self.policy.model_dump_json().encode(),
            selection,
            self.adapter_revision.encode(),
        )

    def _bind(self, scope: str, ticket: Run) -> None:
        if not ticket.current or ticket.scope != scope or self.digest(scope) != ticket.fingerprint:
            raise AnchoraError("PLAN_MISMATCH", "plan")

    @boundary("execute")
    def execute(
        self,
        ledger: Ledger,
        *,
        scope: str,
        run_id: str,
        provider: Callable[[dict], Any],
        store: Callable[[str, bytes], None],
        ttl: int = 60,
        local: bool = False,
        reserve_tokens: int | None = None,
    ) -> tuple[Run, Result]:
        """Call only trusted local code without a reservation. Metered providers require one."""
        run = ledger.get(scope, run_id)
        self._bind(scope, run)
        if local is True:
            if reserve_tokens is not None:
                raise AnchoraError("AMBIGUOUS_BUDGET", "execute")
        elif (
            local is not False
            or type(reserve_tokens) is not int
            or not 0 < reserve_tokens <= run.budget
        ):
            raise AnchoraError("BUDGET_REQUIRED", "execute")
        ticket = ledger.claim(scope, run_id, ttl=ttl)
        if ticket.state != "running":
            raise AnchoraError("RETRY_EXHAUSTED", "execute")

        def invoke(request: dict) -> Any:
            nonlocal ticket
            if reserve_tokens is not None:
                ticket = ledger.dispatch(scope, ticket, reserve=reserve_tokens)
            return provider(request)

        try:
            answer = extract(
                scope_id=scope,
                source=self.source,
                blocks=self.blocks,
                policy=self.policy,
                provider=invoke,
            )
        except AnchoraError:
            if ticket.state == "running":
                ledger.cancel(scope, ticket, actor="worker")
            raise
        charge = answer.usage.total_tokens
        if ticket.state == "dispatched" and charge is None:
            # Caller must explicitly reconcile. Even an apparently empty response may be billed.
            return ticket, answer
        if answer.status != "complete":
            if ticket.state == "dispatched":
                return ledger.reconcile(scope, ticket, actor="worker", charge=charge or 0), answer
            return ledger.cancel(scope, ticket, actor="worker"), answer
        payload = json.dumps(
            {
                "plan": ticket.fingerprint,
                "fields": {i.field: dump_record(i.evidence).decode() for i in answer.items},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        digest = fingerprint(payload)
        # Host stores by content address. An uncommitted object is never a reviewable run.
        try:
            store(digest, payload)
        except Exception:  # noqa: BLE001
            # A host exception can contain private input, even in its error code.
            raise AnchoraError("STORAGE_FAILED", "execute") from None
        return ledger.finish(
            scope, ticket, result=digest, charge=0 if local else (charge or 0)
        ), answer

    @boundary("review")
    def review(
        self, ledger: Ledger, *, scope: str, ticket: Run, payload: bytes, actor: str, accept: bool
    ) -> Run:
        """Repeat source verification against the reviewed bytes immediately before the decision."""
        self._bind(scope, ticket)
        if ticket.state != "review" or fingerprint(payload) != ticket.result:
            raise AnchoraError("RECEIPT_MISMATCH", "review")
        data = json.loads(payload)
        fields = data["fields"]
        if (
            data["plan"] != ticket.fingerprint
            or tuple(fields) != self.policy.fields
            or self.source.snapshot.status != "complete"
        ):
            raise AnchoraError("INCOMPLETE", "review")
        selected = {b.block_id for b in self.blocks}
        for text in fields.values():
            ev = load_record(text.encode())
            if (
                not isinstance(ev, ExtractedEvidence)
                or ev.block_id not in selected
                or verify(
                    scope_id=scope,
                    raw=self.source.raw,
                    version=self.source.version,
                    snapshot=self.source.snapshot,
                    evidence=ev,
                ).status
                != "matched"
            ):
                raise AnchoraError("UNVERIFIED", "review")
        return ledger.review(scope, ticket, actor=actor, result=ticket.result, accept=accept)
