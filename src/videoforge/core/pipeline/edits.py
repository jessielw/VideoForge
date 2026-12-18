"""The user's own command lines for a job's steps (JobSpec.command_edits).

An edit replaces the command(s) of one step and keeps the fingerprint (base) of the command VideoForge made
when it was edited. While VideoForge still makes that same command, the edit is used. Once the job's settings
change it (a bitrate, a tool's path, an option), the edit is dropped: the settings win, and the user is told.
So edits are the last thing to do before a job runs.

Only some steps can be edited (EDITABLE, by step id): the audio and video encodes and the mux. The rest run
inside VideoForge or only feed it (an index, the script's frame count): nothing there is worth changing. A step
whose command is made when its turn comes (Step.refresh: an encode that applies a measured loudness, the mux of a
video encode, which takes the script's frame rate) can't be, since its final command doesn't exist yet. A rule set
can refuse edits altogether (RuleSet.command_edits): a group's rule set promises what its releases are made with.
A job's test encodes and samples make their own commands: an edit doesn't reach them. The program each command runs stays the one VideoForge chose unless videoforge.toml
allows other programs (`[actions] commands = true`), since the server may be open to others.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
import hashlib
import json
import subprocess
from typing import TYPE_CHECKING

from videoforge.core.arguments import split_args
from videoforge.core.config import in_tools_dir, tools_dir
from videoforge.core.job import CommandEdit
from videoforge.core.pipeline.steps import Step

if TYPE_CHECKING:
    from videoforge.core.rule_set import RuleSet

# The steps whose command can be edited, by id: an id, or a prefix ending in "."
EDITABLE = ("audio.", "video", "video.pass1", "video.pass2", "mux")


def _editable_id(step_id: str) -> bool:
    return any(step_id.startswith(e) if e.endswith(".") else step_id == e for e in EDITABLE)


def fingerprint(argvs: Sequence[Sequence[str]]) -> str:
    doc = json.dumps([list(a) for a in argvs])
    return hashlib.sha1(doc.encode("utf-8"), usedforsecurity=False).hexdigest()


def not_editable(step: Step, rule_set: RuleSet | None = None) -> str:
    """Why a step's command can't be edited ("" when it can)."""
    if not step.argvs:
        return "This step runs inside VideoForge"
    if not _editable_id(step.id):
        return "Only the audio and video encodes' and the mux's commands can be edited"
    if rule_set is not None and not rule_set.command_edits:
        return f"The {rule_set.name} rule set doesn't allow editing its commands"
    if step.refresh is not None:
        if step.id == "mux":
            return "The mux's command is completed after the video encode, with the script's frame rate"
        return "This command is completed when its turn comes, with what an earlier step found"
    return ""


def parse(
    texts: Sequence[str], generated: Step, *, allow_commands: bool = False, rule_set: RuleSet | None = None
) -> tuple[CommandEdit, list[str]]:
    """An edit from the command lines as typed (one per piped command), and warnings that don't stop it.
    Raises ValueError for one that can't be used."""
    if reason := not_editable(generated, rule_set):
        raise ValueError(reason)
    if len(texts) != len(generated.argvs):
        raise ValueError(f"This step runs {len(generated.argvs)} command(s): keep the pipe as it is")
    argvs = []
    for n, (text, made) in enumerate(zip(texts, generated.argvs, strict=True), 1):
        where = f"Command {n}" if len(texts) > 1 else "The command"
        try:
            argv = tuple(split_args(text))
        except ValueError:
            raise ValueError(f"{where} has an unclosed double quote") from None
        if not argv:
            raise ValueError(f"{where} is empty")
        if argv[0] != made[0] and not allow_commands and not in_tools_dir(argv[0]):
            raise ValueError(
                f"{where} must still run {made[0]}, or a program in VideoForge's tools folder ({tools_dir()}). "
                "Another program needs `[actions] commands = true` in videoforge.toml"
            )
        argvs.append(argv)
    warnings = []
    written = generated.written
    if written and not any(str(p) in a for p in written for argv in argvs for a in argv):
        warnings.append(f"No command writes {', '.join(p.name for p in written)} any more: the step will fail")
    return CommandEdit(fingerprint(generated.argvs), tuple(argvs)), warnings


def apply(
    steps: list[Step], edits: Mapping[str, CommandEdit], rule_set: RuleSet | None = None
) -> tuple[dict[str, Step], list[Step]]:
    """Use the edits in steps (in place). Returns the steps as VideoForge made them, by id, for those edited;
    and the steps whose edit is stale (their command changed since, or they can't be edited any more)."""
    generated: dict[str, Step] = {}
    stale: list[Step] = []
    for i, step in enumerate(steps):
        edit = edits.get(step.id)
        if edit is None:
            continue
        if not_editable(step, rule_set) or edit.base != fingerprint(step.argvs) or len(edit.argvs) != len(step.argvs):
            stale.append(step)
            continue
        generated[step.id] = step
        steps[i] = replace(step, argvs=edit.argvs)
    return generated, stale


def command_line(argvs: Sequence[Sequence[str]]) -> list[str]:
    """Each command as one line a shell would take (what the editor shows and parse reads back)."""
    return [subprocess.list2cmdline(a) for a in argvs]
