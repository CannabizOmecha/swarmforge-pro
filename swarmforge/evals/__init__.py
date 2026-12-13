"""Evaluation harness for the expert swarm: a fixed task set, a scorer and a baseline.

Run it with `python -m swarmforge.evals --mode mock`. See harness.py for the metrics.
"""
from .harness import DEFAULT_TASKS, METRICS, load_tasks, run_suite, summarise
from .mock import ScriptedLLM

__all__ = ["DEFAULT_TASKS", "METRICS", "ScriptedLLM", "load_tasks", "run_suite", "summarise"]
