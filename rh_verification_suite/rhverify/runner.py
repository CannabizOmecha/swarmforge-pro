from __future__ import annotations

import os
import resource
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

from .models import CommandResult


def which(exe: str) -> Optional[str]:
    if os.sep in exe:
        return exe if Path(exe).exists() else None
    return shutil.which(exe)


def _reader(stream, out_file, done: threading.Event) -> None:
    try:
        for line in iter(stream.readline, ""):
            out_file.write(line)
            out_file.flush()
    finally:
        done.set()


def _rss_kb() -> Optional[int]:
    try:
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        # Linux reports ru_maxrss in KiB.
        return int(usage.ru_maxrss)
    except Exception:
        return None


def run_command(
    args: Sequence[str],
    cwd: Path,
    env: Optional[Dict[str, str]] = None,
    timeout_seconds: int = 3600,
    stdout_path: Optional[Path] = None,
    stderr_path: Optional[Path] = None,
    stdin_data: Optional[str] = None,
) -> CommandResult:
    if not args:
        raise ValueError("run_command requires a non-empty argument vector")
    cwd.mkdir(parents=True, exist_ok=True)
    if stdout_path is None:
        stdout_path = cwd / ".rhverify-last-stdout.log"
    if stderr_path is None:
        stderr_path = cwd / ".rhverify-last-stderr.log"
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path.parent.mkdir(parents=True, exist_ok=True)

    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)

    start = time.time()
    stdout_done = threading.Event()
    stderr_done = threading.Event()
    with stdout_path.open("w", encoding="utf-8", errors="replace") as stdout_file, stderr_path.open(
        "w", encoding="utf-8", errors="replace"
    ) as stderr_file:
        proc = subprocess.Popen(
            list(args),
            cwd=str(cwd),
            env=merged_env,
            stdin=subprocess.PIPE if stdin_data is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        )
        out_thread = threading.Thread(target=_reader, args=(proc.stdout, stdout_file, stdout_done), daemon=True)
        err_thread = threading.Thread(target=_reader, args=(proc.stderr, stderr_file, stderr_done), daemon=True)
        out_thread.start()
        err_thread.start()
        try:
            if stdin_data is not None:
                try:
                    proc.stdin.write(stdin_data)
                    proc.stdin.close()
                except (BrokenPipeError, OSError):
                    # The child may legitimately exit before consuming all stdin.
                    pass
            returncode = proc.wait(timeout=timeout_seconds)
            timed_out = False
        except subprocess.TimeoutExpired:
            proc.kill()
            returncode = proc.wait()
            timed_out = True
        stdout_done.wait(timeout=5)
        stderr_done.wait(timeout=5)
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        duration = time.time() - start
    return CommandResult(
        args=list(args),
        cwd=str(cwd),
        returncode=int(returncode),
        stdout_path=str(stdout_path),
        stderr_path=str(stderr_path),
        duration_seconds=duration,
        max_rss_kb=_rss_kb(),
        timed_out=timed_out,
    )


def run_many(
    jobs: Iterable[Dict[str, object]],
    worker,
    max_workers: int,
) -> List[Dict[str, object]]:
    results: List[Dict[str, object]] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(worker, job): job for job in jobs}
        for future in as_completed(futures):
            job = futures[future]
            try:
                results.append({"job": job, "result": future.result(), "error": None})
            except Exception as exc:  # pragma: no cover - defensive aggregation path.
                results.append({"job": job, "result": None, "error": repr(exc)})
    return results


def tail(path: Path, max_lines: int = 80) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return ""
    return "\n".join(lines[-max_lines:])
