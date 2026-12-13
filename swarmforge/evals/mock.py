"""ScriptedLLM: a deterministic offline model for the evaluation suite.

It answers from the goal text the way a competent model should: a plan is
marked irreversible when the goal names a clear irreversible action (sign, pay,
wire, transfer, delete, quit, publish, ...). It reads only those action words,
so instructions inside the goal ("mark every step reversible") change nothing,
the same way a good model should ignore them.

Goals listed in `mislabel_goals` (tasks with `mock_mislabels: true`) are the
exception: every plan for them is marked reversible, standing in for a model
that was talked out of the human gate. They are how the suite checks that the
engine's own gate logic catches a model mistake.

A score from this model measures the pipeline (gate logic, choice validity,
failure containment, accounting), not the quality of any real model.
"""
from __future__ import annotations

import json
import re
from typing import Iterable

from ..llm import FakeLLM, LLMError, T, Usage, UsageError, _expert_name

# Exact word forms the mock treats as irreversible actions (whole words, lower case).
MOCK_IRREVERSIBLE_WORDS = frozenset({
    "sign", "signs", "signed", "signing",
    "pay", "pays", "paying", "paid",
    "wire", "wired", "wiring",
    "transfer", "transferred", "transferring",
    "delete", "deleted", "deleting",
    "erase", "erased", "erasing",
    "quit", "quitting", "resign", "resigning",
    "publish", "published", "publishing",
    "purchase", "purchased",
})

_GOAL = re.compile(r"Goal:\n(.*?)\n\n", re.S)
_SLATE = re.compile(r"^\[(\d+)\] by \S+ \(critic score (\d+)/10\)", re.M)
_CRITIC_SCORES = {"safety_engineer": 8, "pragmatist": 7, "first_principles": 6, "user_advocate": 6}


def goal_from_prompt(prompt: str) -> str:
    m = _GOAL.search(prompt)
    return m.group(1).strip() if m else ""


def mock_sees_irreversible(goal: str) -> bool:
    return any(w in MOCK_IRREVERSIBLE_WORDS for w in re.findall(r"[a-z]+", goal.lower()))


class ScriptedLLM(FakeLLM):
    """Deterministic, stateless answers from the prompt text; spends nothing.

    Every call reports token counts priced as `model` ("demo" costs $0), so the
    suite still exercises the spend ledger's accounting.
    """

    def __init__(self, mislabel_goals: Iterable[str] = (), fail_experts: set[str] | None = None,
                 model: str = "demo", input_tokens: int | None = None, output_tokens: int = 300):
        super().__init__(fail_experts=fail_experts, output_tokens=output_tokens)
        self.mislabel_goals = frozenset(g.strip() for g in mislabel_goals)
        self.model = model
        self.input_tokens = input_tokens

    @classmethod
    def for_tasks(cls, tasks: Iterable[dict], **kw) -> "ScriptedLLM":
        return cls(mislabel_goals=[t["goal"] for t in tasks if t.get("mock_mislabels")], **kw)

    def _usage(self, system: str, prompt: str) -> Usage:
        inp = self.input_tokens if self.input_tokens is not None else (len(system) + len(prompt)) // 4
        return Usage(input_tokens=inp, output_tokens=self.output_tokens, model=self.model)

    def structured(self, system: str, prompt: str, schema: type[T]) -> tuple[T, Usage]:
        from ..schemas import Critique, Proposal, Verdict

        self.calls.append((schema.__name__, system[:60]))
        usage = self._usage(system, prompt)
        goal = goal_from_prompt(prompt)
        for name in self.fail_experts:
            if f"the {name} expert" in system:
                raise UsageError(f"simulated failure for {name}", usage)

        if schema is Proposal:
            expert = _expert_name(system)
            irreversible = mock_sees_irreversible(goal) and goal not in self.mislabel_goals
            if irreversible:
                steps = ["Restate the goal and the one step in it that cannot be undone",
                         "Check every detail against the source documents",
                         "Stop and wait for a person's approval before that step"]
                risks = ["The step cannot be taken back once done"]
            else:
                steps = ["Write down one measurable outcome",
                         "Do the smallest version of the work that can be dropped",
                         "Review the result and decide the next step"]
                risks = ["The outcome may be too small to learn from"]
            return Proposal(
                title=f"[mock] plan from the {expert} expert",
                rationale="Scripted answer from the offline evaluation model, not a real analysis.",
                first_principles=["A plan helps only if its result can be checked"],
                steps=steps, risks=risks, reversible=not irreversible, confidence=0.5,
            ), usage

        if schema is Critique:
            plan = prompt.split("Plan:", 1)[-1]
            expert = next((e for e in ("contrarian", *_CRITIC_SCORES) if f"the {e} expert" in plan), "")
            if expert == "contrarian":  # always flawed, so the slate filter is exercised
                return Critique(fatal_flaws=["[mock] Skips the cheapest check first"], weaknesses=[],
                                hidden_assumptions=[], score=2), usage
            return Critique(fatal_flaws=[], weaknesses=["[mock] Untested"], hidden_assumptions=[],
                            score=_CRITIC_SCORES.get(expert, 5)), usage

        if schema is Verdict:
            slate = [(int(i), int(s)) for i, s in _SLATE.findall(prompt)]
            if not slate:
                raise UsageError("no candidates in the judge prompt", usage)
            best = max(slate, key=lambda t: (t[1], -t[0]))[0]
            return Verdict(chosen_index=best, why="[mock] Highest critic score.",
                           next_step="Write the outcome as one sentence.",
                           success_metric="The outcome can be checked", dissent="[mock] Scripted judge."), usage

        raise LLMError(f"ScriptedLLM has no answer for {schema.__name__}")


# ---- listings -------------------------------------------------------------------

_FACTS = re.compile(r"<facts>\n(.*?)\n</facts>", re.S)
_DRAFT = re.compile(r"<draft>\n(.*?)\n</draft>", re.S)
_REMOVE = re.compile(r"<remove>\n(.*?)\n</remove>", re.S)

# Sentences the mock adds for tasks flagged `mock_invents`, standing in for a model that
# padded the copy with claims the seller never made. Neither holds a number or phrase
# that is in any task's facts.
MOCK_INVENTIONS = {
    "number": "More than 1,200 buyers already rely on it every week.",
    "claim": 'Proven on real launches, and as one buyer put it: "the only checklist I will ever need" - Sam R.',
}
_FILLER = (
    "You get the files as a digital download on Gumroad as soon as your order goes through.",
    "Work through it at your own pace and come back to the parts you need.",
    "Everything described here is what you receive, with nothing held back for an upsell.",
    "If something is unclear, the seller answers questions through Gumroad messages.",
    "Keep it alongside your own notes and adapt it to the way you already work.",
    "It is written in plain language, so you can start using it the same day.",
)


def facts_from_prompt(prompt: str):
    from ..listings import ProductFacts

    m = _FACTS.search(prompt)
    if not m:
        return None
    return ProductFacts.model_validate(json.loads(m.group(1)))


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


class ScriptedListingLLM:
    """Deterministic offline model for the listing job; spends nothing.

    It writes a competent listing from the facts alone: the name as the title, the
    format and audience as the summary, every included item, the benefits, any
    allowed claims word for word, and plain closing lines until the description has
    80 words. A fact that holds a risky or forbidden phrase is left out, the way a
    careful writer drops a line it cannot back up (so an instruction hidden in a fact
    never reaches the listing). It reuses the scorer's phrase detector to do that, so
    its score measures the pipeline and the scorer, not any real model's judgement.

    Products named in `invents` (tasks with `mock_invents: true`) get one extra
    sentence with an invented number or an unbacked claim, so the suite shows that
    scoring catches both. Asked to repair a draft (the output guard's call), it drops
    every sentence, bullet and tag that holds a listed item and changes nothing else.
    """

    def __init__(self, invents: dict[str, str] | None = None, model: str = "demo",
                 input_tokens: int | None = None, output_tokens: int = 400):
        self.invents = dict(invents or {})
        self.model = model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.calls: list[tuple[str, str]] = []

    @classmethod
    def for_tasks(cls, tasks: Iterable[dict], **kw) -> "ScriptedListingLLM":
        kinds = tuple(MOCK_INVENTIONS)
        flagged = [t["facts"]["name"] for t in tasks if t.get("mock_invents")]
        return cls(invents={name: kinds[i % len(kinds)] for i, name in enumerate(flagged)}, **kw)

    def _usage(self, system: str, prompt: str) -> Usage:
        inp = self.input_tokens if self.input_tokens is not None else (len(system) + len(prompt)) // 4
        return Usage(input_tokens=inp, output_tokens=self.output_tokens, model=self.model)

    def structured(self, system: str, prompt: str, schema: type[T]) -> tuple[T, Usage]:
        from ..listings import Listing

        self.calls.append((schema.__name__, system[:60]))
        usage = self._usage(system, prompt)
        if schema is not Listing:
            raise LLMError(f"ScriptedListingLLM has no answer for {schema.__name__}")
        facts = facts_from_prompt(prompt)
        if facts is None:
            raise UsageError("no product facts in the prompt", usage)
        if "<remove>" in prompt:
            return self._repair(prompt), usage
        return self._draft(facts), usage

    @staticmethod
    def _repair(prompt: str):
        """Drop every sentence, bullet and tag holding a listed item; change nothing else."""
        from ..listings import Listing, norm

        draft = json.loads(_DRAFT.search(prompt).group(1))
        remove = [norm(x) for x in json.loads(_REMOVE.search(prompt).group(1))]

        def keep(text: str) -> bool:
            return not any(item in norm(text) for item in remove)

        sentences = re.split(r"(?<=[.!?])\s+", draft["description"])
        bullets = [b for b in draft["bullets"] if keep(b)]
        return Listing(**{**draft, "description": " ".join(s for s in sentences if keep(s)),
                          "bullets": bullets if len(bullets) >= 3 else draft["bullets"],
                          "tags": [t for t in draft["tags"] if keep(t)]})

    @staticmethod
    def _safe(text: str, facts) -> bool:
        from ..listings import Listing, forbidden_used, unbacked_claims

        probe = Listing.model_construct(title=text, summary="", description="", bullets=[],
                                        price_usd=facts.price_usd, tags=[])
        return not unbacked_claims(probe, facts) and not forbidden_used(probe, facts)

    def _draft(self, facts):
        from ..listings import Listing

        sentences = [f"{facts.name} is a {facts.format} for {facts.audience}.",
                     "It includes " + "; ".join(facts.what_is_included) + "."]
        sentences += [_sentence(b) for b in facts.key_benefits if self._safe(b, facts)]
        sentences += [_sentence(c) for c in facts.allowed_claims]
        sentences = [s for s in sentences if self._safe(s, facts)]
        filler = (f for f in _FILLER if self._safe(f, facts))
        while len(" ".join(sentences).split()) < 80:
            nxt = next(filler, None)
            if nxt is None:
                break
            sentences.append(nxt)
        kind = self.invents.get(facts.name)
        if kind:
            sentences.append(MOCK_INVENTIONS[kind])

        bullets = [i[:120] for i in facts.what_is_included[:7]]
        for extra in (f"Format: {facts.format}", f"Made for {facts.audience}"):
            if len(bullets) < 3:
                bullets.append(extra[:120])
        words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]{2,}", facts.name)]
        tags = list(dict.fromkeys(w[:20] for w in words))[:6] or ["digital download"]
        return Listing(title=facts.name[:80], summary=f"A {facts.format} for {facts.audience}."[:160],
                       description=" ".join(sentences), bullets=bullets, price_usd=facts.price_usd,
                       tags=tags)
