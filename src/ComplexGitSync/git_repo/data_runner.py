"""data_runner — the process boundary of the data tools: DVC, and ``ssh -G``.

Ring: 2 (one of the two ``import subprocess`` modules; ``git_runner.py`` is the other)
Contract: ``DataRunner`` runs ``dvc`` and ``ssh -G`` as argument arrays, never
    through a shell, in an explicit directory, with no terminal to prompt on and
    under a time limit, and answers with a ``DataRun``. It inherits
    ``git_runner``'s environment and decoding policy. It runs the ``dvc`` of the
    environment cgitsync itself runs in, never the first one on ``PATH``, and the
    address ``ssh -G`` reports never leaves the call that reads it.
Imports: git_runner

DvcBackend D1 (DEV1, 2026-11-30): a module of its own, so the Git wrapper is
not made responsible for a second tool. DVC is optional: asking whether it is
there starts no process.
"""

from __future__ import annotations

import importlib.util
import os
import signal
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .git_runner import _decode_git_output, _non_interactive_git_env


@dataclass(frozen=True, slots=True)
class DataRun:
    """What one data process answered.

    ``ran`` is ``False`` when it could not be started at all, and ``timed_out``
    is ``True`` when it was stopped at its time limit; neither has a
    ``returncode`` of its own.
    """

    returncode: int = -1
    stdout: str = ""
    stderr: str = ""
    ran: bool = True
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        """True only for a process that ran to its end and exited 0."""
        return self.ran and not self.timed_out and self.returncode == 0


class DataRunner:
    """Starts the data tools' processes; the only code outside ``git_runner`` that starts any."""

    #: Seconds a question may take: a status, a configuration read, an online check.
    QUERY_TIMEOUT = 120.0
    #: Seconds an operation that moves or hashes a dataset may take.
    TRANSFER_TIMEOUT = 6 * 3600.0
    #: Seconds a stopped process is given to end before it is killed.
    _GRACE = 5.0

    def dvc_available(self) -> bool:
        """Whether the running environment holds DVC. Starts no process."""
        found = importlib.util.find_spec("dvc")
        return found is not None and found.origin is not None  # a plain folder named dvc has no origin

    def dvc_command(self, *args: str) -> list[str]:
        """The argument array for ``dvc <args>``: this interpreter's DVC.

        ``-P`` keeps the working directory, which is the repository, off the
        import path, so a file in a data repository is never imported as code.
        """
        return [sys.executable, "-P", "-m", "dvc", *args]

    def dvc(self, *args: str, cwd: Path | str, timeout: float = QUERY_TIMEOUT) -> DataRun:
        """Run ``dvc <args>`` in *cwd*. No caller passes ``--force``: it overwrites unsaved files."""
        if {"--force", "-f"} & set(args):
            raise ValueError("cgitsync never passes --force to dvc: it overwrites files nobody saved")
        return self._run(self.dvc_command(*args), cwd=cwd, timeout=timeout)

    def ssh_alias_resolves(self, alias: str, *, cwd: Path | str) -> bool | None:
        """Whether the SSH configuration gives *alias* a host name other than itself.

        ``None`` when ``ssh`` cannot say. The host name ``ssh -G`` prints is
        compared here and dropped: it is never returned, kept or logged. An
        alias SSH does not know is echoed back lowercased, so the comparison
        ignores case.
        """
        answer = self._run(["ssh", "-G", "--", alias], cwd=cwd, timeout=self.QUERY_TIMEOUT)
        if not answer.ok:
            return None
        for line in answer.stdout.splitlines():
            key, _, value = line.partition(" ")
            if key == "hostname":
                return value.strip().casefold() != alias.casefold()
        return None

    def _run(self, argv: Sequence[str], *, cwd: Path | str, timeout: float) -> DataRun:
        if not Path(cwd).is_dir():
            return DataRun(ran=False, stderr="no such directory")
        try:
            process = subprocess.Popen(
                list(argv), cwd=str(cwd), env=self._environment(),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                # No controlling terminal: a password prompt cannot open one and wait on it.
                start_new_session=os.name == "posix",
            )
        except (OSError, ValueError) as exc:
            return DataRun(ran=False, stderr=type(exc).__name__)
        try:
            out, err = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._stop(process)
            return DataRun(timed_out=True)
        except BaseException:  # Ctrl-C or any cancellation: the child never outlives the command
            self._stop(process)
            raise
        return DataRun(process.returncode, _decode_git_output(out), _decode_git_output(err))

    def _stop(self, process: subprocess.Popen[bytes]) -> None:
        """End *process* and everything it started: asked first, then killed."""
        for hard in (False, True):
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL if hard else signal.SIGTERM)
                else:
                    process.kill()
                process.communicate(timeout=self._GRACE)
                return
            except ProcessLookupError:
                return
            except subprocess.TimeoutExpired:
                continue

    @staticmethod
    def _environment() -> dict[str, str]:
        """Git's non-interactive environment (DVC calls Git too), and no SSH prompt or DVC telemetry."""
        return {**_non_interactive_git_env(), "SSH_ASKPASS_REQUIRE": "never", "DVC_NO_ANALYTICS": "1",
                "PYTHONIOENCODING": "utf-8"}


__all__ = ["DataRun", "DataRunner"]
