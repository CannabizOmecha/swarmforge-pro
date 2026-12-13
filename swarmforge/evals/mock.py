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
