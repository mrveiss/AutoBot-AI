# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The files of a Redis restore on the node: their names, the lines that exchange them, what each may hold (#24367).

Two rules hold in the lines below. A ``sudo`` that fails is never taken for an answer: a line goes on only after a
command that ran and said yes, so "it is not there" is asked as such. And a line that was given up by the SLM may
still run on the node later: what it needs is renamed or removed before the restore ends, so it then does nothing.
For the append-only folder that is the folder made from the backup: without it under its name, the live one is not
moved. A Redis that starts without the live folder begins an empty one and ignores the data file, so the SLM asks for
it before every start of the way back.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class RestoreFiles:
    """The names one restore uses, all in Redis's own directory so that a move is a rename."""

    data_file: str
    token: str
    saved_at: str = ""  # when Redis was asked for the save before the stop
    append_only: str = ""  # the folder of the append-only data; empty when Redis keeps none (#24386)

    @property
    def directory(self) -> str:
        return str(PurePosixPath(self.data_file).parent)

    @property
    def data_name(self) -> str:
        return PurePosixPath(self.data_file).name

    @property
    def workdir(self) -> str:
        """Where the append-only data is made from the backup."""
        return f"{self.directory}/slm-restore-{self.token}"

    @property
    def made(self) -> str:
        """The append-only folder made from the backup, until it takes the live one's place."""
        return f"{self.workdir}/{PurePosixPath(self.append_only).name}"

    @property
    def made_unused(self) -> str:
        """The made folder on the way back, out of reach of a swap that is still to come."""
        return f"{self.made}.unused"

    @property
    def append_only_previous(self) -> str:
        """The append-only data Redis had before."""
        return f"{self.append_only}.before-restore-{self.token}"

    def append_only_set_aside(self, attempt: int) -> str:
        """`set_aside`, for the append-only folder."""
        return f"{self.append_only}.failed-restore-{self.token}-{attempt}"

    @property
    def kept(self) -> list[str]:
        """What a restore that worked leaves of the data Redis had before."""
        return [self.previous, self.append_only_previous] if self.append_only else [self.previous]

    @property
    def staged(self) -> str:
        """The complete copy of the backup, until it takes the data file's place."""
        return f"{self.data_file}.restore-{self.token}"

    @property
    def unused(self) -> str:
        """The staged copy on the way back. While it is there, the data file was never replaced."""
        return f"{self.data_file}.unused-restore-{self.token}"

    @property
    def previous(self) -> str:
        """The data Redis had before."""
        return f"{self.data_file}.before-restore-{self.token}"

    def set_aside(self, attempt: int) -> str:
        """What lay in the data file's place at one *attempt* to go back; each has its own, so none is overwritten."""
        return f"{self.data_file}.failed-restore-{self.token}-{attempt}"

    @property
    def as_of(self) -> str:
        """How recent the previous data is."""
        if self.append_only:
            return f"its append-only files hold every change up to the stop, its data file those up to {self.saved_at}"
        return f"all of it up to {self.saved_at}; later changes only if Redis saved them when it stopped"


def stage_command(files: RestoreFiles, upload: str) -> str:
    """Move the upload into Redis's directory: owner as that directory, mode as the present data file."""
    staged, data_file = shlex.quote(files.staged), shlex.quote(files.data_file)
    return (
        f"sudo cp -- {shlex.quote(upload)} {staged} && "
        f"sudo chown --reference={shlex.quote(files.directory)} -- {staged} && "
        f"if sudo test -e {data_file}; then sudo chmod --reference={data_file} -- {staged}; "
        f"else sudo chmod 640 -- {staged}; fi"
    )


#: Made, live, previous. One root shell asks and moves, so that no wait for a ``sudo`` lies between the question
#: whether the made folder is still there and the move of the live one. A ``sudo`` that fails moves nothing.
_EXCHANGE_FOLDERS = 'test -d "$1" && mv -T -- "$2" "$3" && mv -T -- "$1" "$2"'


def swap_command(files: RestoreFiles) -> str:
    """Give the staged file the data file's name and keep the present data file under a second one.

    The second name comes first and the rename replaces the file in one step, so there is no moment without one.
    """
    staged, data_file = shlex.quote(files.staged), shlex.quote(files.data_file)
    line = (
        f"sudo test -e {staged} && sudo ln -T -- {data_file} {shlex.quote(files.previous)} && "
        f"sudo mv -f -T -- {staged} {data_file}"
    )
    if not files.append_only:
        return line
    made, live = shlex.quote(files.made), shlex.quote(files.append_only)
    names = shlex.join([files.made, files.append_only, files.append_only_previous])
    return (
        f"sudo test -d {made} && sudo test -d {live} && {line} && "
        f"sudo sh -c {shlex.quote(_EXCHANGE_FOLDERS)} sh {names}"
    )


def keep_command(files: RestoreFiles) -> str:
    """Give the data file its second name when the swap was never sent; a start may make Redis write over that file."""
    staged, previous = shlex.quote(files.staged), shlex.quote(files.previous)
    return (
        f"sudo test -e {staged} && "
        f"{{ sudo test -e {previous} || sudo ln -T -- {shlex.quote(files.data_file)} {previous}; }}"
    )


def put_back_command(files: RestoreFiles, attempt: int) -> str:
    """Undo the swap as far as it came; it ends well only when the data file is the previous one.

    The staged copy is renamed first, out of reach of a swap that is still to come. If that worked, or an earlier
    attempt did it, the data file was never replaced. Otherwise whatever differs from the previous file is set aside
    and the previous file gets a second name in its place. Both names stay until Redis is known to run on that data: a
    Redis that someone starts meanwhile, or one that reads another file, writes its own data over the data file.
    Only a data file that was never replaced may go without the second name: where no such name can be made, that is
    why the swap failed, and it must not keep Redis off.
    """
    staged, unused = shlex.quote(files.staged), shlex.quote(files.unused)
    data_file, previous = shlex.quote(files.data_file), shlex.quote(files.previous)
    aside = shlex.quote(files.set_aside(attempt))
    return (
        f"{_disarm_append_only(files)}"
        f"{{ sudo mv -f -T -- {staged} {unused} 2>/dev/null || sudo test ! -e {staged}; }} && "
        f"{{ sudo test -e {unused} || sudo test {data_file} -ef {previous} || "
        f"{{ sudo test -e {previous} && "
        f"{{ sudo test ! -e {data_file} || sudo mv -n -T -- {data_file} {aside}; }} && "
        f"sudo ln -T -- {previous} {data_file}; }}; }} && "
        f"{{ sudo test -e {previous} || sudo ln -T -- {data_file} {previous} || sudo test -e {unused}; }} && "
        f"sudo test -e {data_file}"
        f"{_put_back_append_only(files, attempt)}"
    )


def _disarm_append_only(files: RestoreFiles) -> str:
    """Rename the made folder first, so that a late swap no longer moves the live folder away."""
    if not files.append_only:
        return ""
    made, unused = shlex.quote(files.made), shlex.quote(files.made_unused)
    return f"{{ sudo mv -T -- {made} {unused} 2>/dev/null || sudo test ! -e {made}; }} && "


def start_guard_command(files: RestoreFiles) -> str:
    """Succeeds only when a start can't begin an empty append-only folder in place of the previous one."""
    live, previous = shlex.quote(files.append_only), shlex.quote(files.append_only_previous)
    return f"sudo test -d {live} || {{ sudo test -d {shlex.quote(files.directory)} && sudo test ! -e {previous}; }}"


def _put_back_append_only(files: RestoreFiles, attempt: int) -> str:
    """The same for the append-only folder, which has one name at a time: it was moved, so it is moved back."""
    if not files.append_only:
        return ""
    live, previous = shlex.quote(files.append_only), shlex.quote(files.append_only_previous)
    aside = shlex.quote(files.append_only_set_aside(attempt))
    return (
        f" && {{ sudo test ! -e {previous} || {{ sudo test -e {previous} && "
        f"{{ sudo test ! -e {live} || sudo mv -T -- {live} {aside}; }} && sudo mv -T -- {previous} {live}; }}; }} && "
        f"sudo test -d {live}"
    )


def files_in_listing(files: RestoreFiles, listing: str) -> list[str]:
    """The files of this restore in the output of ``ls`` for Redis's directory."""
    return [f"{files.directory}/{name}" for name in listing.splitlines() if files.token in name]


def what_is_left(files: RestoreFiles, left: list[str] | None) -> str:
    """Names each of the files *left* on the node with what it may hold; None: the node did not list them."""
    if left is None:
        return f". The node did not say which files this restore left there: their names contain {files.token}"
    holds = {
        files.staged: "the copy of the backup, never used",
        files.unused: "the copy of the backup, never used",
        files.previous: f"the data Redis had before ({files.as_of})",
    }
    if files.append_only:
        holds[files.append_only_previous] = "the append-only files Redis had before"
        holds[files.workdir] = "the restore's working folder, with the copy of the backup and what was made from it"
    unsure = (
        "what was in the data file's place: the restored data, or data Redis wrote during the restore, so compare it "
        "before you remove it"
    )
    aside = (
        "what was in the append-only folder's place: the restored data, with whatever was written to it during the "
        "restore, so compare it before you remove it"
    )
    aside_start = f"{files.append_only}.failed-restore-" if files.append_only else None
    named = [
        f"{path} holds {holds.get(path, aside if aside_start and path.startswith(aside_start) else unsure)}"
        for path in left
    ]
    return f". Left on the node: {'. '.join(named)}" if named else ""
