"""Evaluation harness: fixed task sets, deterministic scorers and a per-suite baseline.

Two suites: `listings` (draft Gumroad product listings; see swarmforge/listings.py)
and `gates` (the expert swarm's human-approval gate; see harness.py). Run them with
`python -m swarmforge.evals --mode mock`.
"""
from .harness import DEFAULT_TASKS, METRICS, load_tasks, run_suite, summarise
from .listing_suite import DEFAULT_LISTING_TASKS, load_listing_tasks, run_listing_suite
from .mock import ScriptedListingLLM, ScriptedLLM

__all__ = ["DEFAULT_LISTING_TASKS", "DEFAULT_TASKS", "METRICS", "ScriptedListingLLM", "ScriptedLLM",
           "load_listing_tasks", "load_tasks", "run_listing_suite", "run_suite", "summarise"]
